"""The local panel: one for every Flock of this computer.

It listens on 127.0.0.1 only. Other websites cannot use it: the Host header must be local (DNS rebinding) and every API call needs a
token (CSRF). Nor can the other users of this computer, or an agent that may only reach the network: they can connect too, so the page does
not carry the token. `flk dashboard` opens it with a ticket that works once, which the browser changes for the token and keeps. The prototypes
that agents make are pages with their own code, so they are served from another port: for the browser that is another site, which can neither
read the token nor give orders.
"""
from __future__ import annotations

from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import webbrowser

from flock import __version__
from flock.budget import probes
from flock.budget.quota import Quota
from flock.common import config as cfg, exit_codes, git, io, paths, proc
from flock.control import mail, projects, results
from flock.control.session import Session

_FILES = {"/app.css": "text/css", "/app.js": "text/javascript", "/mark.svg": "image/svg+xml",
          "/fonts/schibsted-grotesk-latin-wght-normal.woff2": "font/woff2", "/fonts/jetbrains-mono-latin-wght-normal.woff2": "font/woff2"}
_PAGE = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
         ".jpg": "image/jpeg", ".webp": "image/webp", ".woff2": "font/woff2"}
MAX_BODY = 200_000
_open = build_opener(ProxyHandler({})).open  # Never through the proxy of the person: it is this computer, and the token goes in the request.
_READS = {f"/api/{name}" for name in ("overview", "flow", "results", "diff", "file", "log", "picture")}


class Hub:
    """Every project of the person, opened when somebody looks at it."""

    def __init__(self, home: Session | None = None):
        self.sessions: dict[str, Session] = {}
        self.lock, self.token, self.secret = threading.RLock(), secrets.token_urlsafe(24), secrets.token_urlsafe(16)
        self.tickets: set[str] = set()
        self.config = cfg.load()
        self.watch, self.quota, self.trial = cfg.Watch(self.config, None), Quota(self.config), 0
        if home:
            self.sessions[projects.register(home.root)] = home

    def close(self) -> None:
        self.quota.close()

    def ticket(self) -> str:
        """For one address that opens the panel. The arguments of a browser can be seen by every user, so it is worth nothing once used."""
        with self.lock:
            self.tickets.add(ticket := secrets.token_urlsafe(16))
        return ticket

    def enter(self, ticket: str) -> dict | None:
        with self.lock:
            if ticket not in self.tickets:
                return None
            self.tickets.remove(ticket)
        return {"token": self.token}

    def session(self, key: str) -> Session:
        with self.lock:
            if key not in self.sessions:
                found = next((p for p in projects.listing() if p["id"] == key), None)
                if not found:
                    raise ValueError("No conozco ese proyecto")
                if not found["here"]:
                    raise ValueError(f"No encuentro la carpeta {found['path']}")
                self.sessions[key] = Session(Path(found["path"]))
            self.sessions[key].watch.refresh()
            return self.sessions[key]

    # ---------------------------------------------------------------- looking
    def overview(self) -> dict:
        """One card per project, and the accounts, which are common to all."""
        self.watch.refresh()
        flows = []
        for p in projects.listing():
            card = {"id": p["id"], "name": p["name"], "path": p["path"], "here": p["here"], "error": "", "run": None, "tasks": {}, "questions": [], "queue": 0,
                    "supervisor": False, "working": [], "moved_at": p.get("seen", 0)}
            if p["here"]:
                try:
                    card |= self._card(self.session(p["id"]))
                except (ValueError, OSError, git.GitError) as exc:  # A broken project must not hide the others.
                    card["error"] = str(exc)
            flows.append(card)
        return {"now": time.time(), "version": __version__, "flows": flows, "quota": self.quota.snapshot(), "levels": list(cfg.LEVELS),
                "level": self.config["autonomy"]["level"]}

    @staticmethod
    def _card(s: Session) -> dict:
        run, store = s.store.last_run(), s.store
        if not run:
            return {"queue": len(store.queue())}
        counts, working = {}, []
        for t in store.all("SELECT key, title, status, step, account, model, started_at FROM tasks WHERE run_id=? ORDER BY position", run["id"]):
            counts[t["status"]] = counts.get(t["status"], 0) + 1
            if t["status"] in ("running", "checking", "integrating"):
                working.append({k: t[k] for k in ("key", "title", "status", "step", "account", "model", "started_at")})
        last = store.one("SELECT ts, kind, text FROM events WHERE run_id=? ORDER BY id DESC LIMIT 1", run["id"])
        return {"run": {k: run[k] for k in ("id", "title", "status", "level", "created_at", "finished_at", "base_branch")}, "tasks": counts, "working": working,
                "questions": [{k: q[k] for k in ("id", "kind", "type", "sender", "text", "options", "created_at")} for q in mail.open_questions(store)],
                "queue": len(store.queue()), "supervisor": store.supervisor_alive(), "last": last, "spent": store.spent(run["id"]),
                "moved_at": last["ts"] if last else run["created_at"]}

    def flow(self, key: str, run_id: str | None = None) -> dict:
        """Everything about one job of a project: the open one, or an earlier one."""
        s = self.session(key)
        snap, lanes = s.snapshot(run_id or None), {}
        if snap["run"]:
            store, run_id = s.store, snap["run"]["id"]
            for t in store.all("SELECT ts, task_id, duration_s, outcome FROM turns WHERE run_id=? AND kind='worker' ORDER BY id", run_id):
                lanes.setdefault(t["task_id"], []).append({"kind": "turn", "start": t["ts"] - t["duration_s"], "end": t["ts"], "outcome": t["outcome"]})
            for g in store.all("SELECT ts, task_id, verdict, result FROM gates WHERE run_id=? ORDER BY id", run_id):
                took = g["result"].get("duration_s") or 0
                lanes.setdefault(g["task_id"], []).append({"kind": "check", "start": g["ts"] - took, "end": g["ts"], "outcome": g["verdict"]})
        for t in snap["tasks"]:
            t["lane"] = sorted(lanes.get(t["id"], []), key=lambda x: x["start"])
        history = s.store.all("SELECT id, title, status, created_at, finished_at FROM runs WHERE status!='queued' ORDER BY created_at DESC LIMIT 30")
        return {**snap, "id": key, "kinds": cfg.kinds(s.config), "history": history, "trials": self._trials(key, s, run_id)}

    def _trials(self, key: str, s: Session, run_id: str | None) -> list[dict]:
        """Where each prototype can be tried."""
        return [{"choice": p["choice"], "name": p["name"], "chosen": p["chosen"],
                 "url": f"http://127.0.0.1:{self.trial}/{self.secret}/{key}/{run_id}/{p['choice']}/index.html"}
                for p in (results.prototypes(s, run_id) if run_id and self.trial else [])]

    def trial_file(self, path: str) -> Path | None:
        """The file of a prototype for an address of the other port."""
        parts = unquote(path).strip("/").split("/")
        if len(parts) < 5 or not secrets.compare_digest(parts[0].encode(), self.secret.encode()):
            return None
        try:
            found = next((p for p in results.prototypes(self.session(parts[1]), parts[2]) if str(p["choice"]) == parts[3]), None)
        except ValueError:
            return None
        if not found:
            return None
        root = Path(found["folder"]).resolve()
        try:
            file = root.joinpath(*parts[4:]).resolve()
        except ValueError:  # A name with a null character.
            return None
        hidden = any(part.startswith(".") for part in parts[4:])
        return file if file.is_file() and root in file.parents and not hidden and file.suffix.lower() in _PAGE else None

    def read(self, path: str, ask: dict[str, str]) -> tuple[str, bytes] | dict:
        """The GET side of the API: JSON, or (type, bytes)."""
        if path not in _READS:
            raise KeyError(path)
        if path == "/api/overview":
            return self.overview()
        key, run_id = ask.get("id", ""), ask.get("run")
        if path == "/api/flow":
            return self.flow(key, run_id)
        s = self.session(key)
        run = s.store.run(run_id) if run_id else s.store.last_run()
        if not run:
            raise ValueError("No existe ese trabajo")
        if path == "/api/results":
            return results.of(s, run)
        if path == "/api/diff":
            return {"text": results.diff(s, run, ask.get("name"))}
        if path == "/api/file":
            return {"text": results.text(s, run, ask.get("name", ""))}
        if path == "/api/log":
            return {"text": results.log(s, run, ask.get("task", ""), ask.get("checks") == "1")}
        wanted = next((p for p in results.pictures(s, run["id"]) if p["path"] == ask.get("path")), None)
        if not wanted:
            raise ValueError("No existe esa imagen")
        file = paths.state_dir(s.root) / "runs" / run["id"] / wanted["path"]
        return results.IMAGES[file.suffix.lower()], file.read_bytes()

    # ---------------------------------------------------------------- doing
    def act(self, body: dict) -> dict:
        action = body.get("action")
        if action == "ticket":  # Another `flk dashboard` of the same person.
            return {"ticket": self.ticket()}
        if action == "quota":
            probes.refresh(self.quota)
            return {}
        if action == "add":
            return {"id": self._add(str(body["path"]))}
        if action == "forget":
            projects.forget(str(body["id"]))
            return {}
        s = self.session(str(body["id"]))
        if action == "start":
            if body.get("level") not in (None, *cfg.LEVELS):
                raise ValueError("Nivel desconocido")
            run_id = s.start(str(body["goal"]).strip(), level=body.get("level"), size=body.get("size") or None)
            s.ensure_supervisor()
            return {"run": run_id, "queued": s.store.run(run_id)["status"] == "queued"}
        if action == "answer":
            s.answer(str(body["text"]), str(body["question"]))
        elif action == "send":
            s.send(str(body["to"]), str(body["text"]), urgent=bool(body.get("urgent")))
        elif action == "level":
            if body["level"] not in cfg.LEVELS:
                raise ValueError("Nivel desconocido")
            s.set_level(body["level"])
        elif action == "size":
            s.set_size(str(body["size"]))
        elif action == "change":
            s.change_task(str(body["key"]), kind=body.get("kind"), difficulty=body.get("difficulty"))
        elif action == "cancel":
            s.cancel_task(str(body["key"]))
        elif action in ("first", "remove"):
            s.queued(str(body["run"]), action)
        elif action in ("pause", "stop", "resume"):
            getattr(s, action)()
            return {}
        else:
            raise ValueError("Acción desconocida")
        s.ensure_supervisor()
        return {}

    def _add(self, path: str) -> str:
        """Bring in a folder of the person. Flock makes a repository in it only when the first job starts from the terminal."""
        folder = Path(path.strip().strip('"')).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise ValueError("Escribe la ruta completa de una carpeta que exista")
        root = git.toplevel(folder)
        if root is None or git.head(root) is None:
            raise ValueError(f"{folder.name} aún no es un proyecto de Flock. Ejecuta allí: flk init")
        return projects.register(root)

    def keep_quota_fresh(self) -> None:
        while True:
            every = float(self.config["quota"]["refresh_s"])
            probes.refresh(self.quota, max_age_s=every)
            time.sleep(every)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets two programs share a port, and the browser could reach the wrong one.
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    policy = "default-src 'none'"

    def log_message(self, *args) -> None:
        pass

    def reply(self, code: int, body: bytes, kind: str = "application/json", cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind if kind.startswith(("font", "image/")) and "svg" not in kind else f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", self.policy)
        self.end_headers()
        self.wfile.write(body)

    def json(self, code: int, data) -> None:
        self.reply(code, json.dumps(data, ensure_ascii=False).encode())

    def local(self) -> bool:
        return (self.headers.get("Host") or "").rsplit(":", 1)[0] in ("127.0.0.1", "localhost")


def handler(hub: Hub):
    class Handler(_Base):
        @property
        def policy(self) -> str:
            # Lanes set their position with element styles through the DOM, which this allows. Pictures arrive with the token, as blobs.
            return ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob:; connect-src 'self'; "
                    f"frame-src http://127.0.0.1:{hub.trial or 1}; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")

        def allowed(self) -> bool:
            if not self.local() or not secrets.compare_digest((self.headers.get("X-Flock-Token") or "").encode(), hub.token.encode()):
                self.json(403, {"error": "Ábrelo desde una terminal con: flk dashboard"})
                return False
            return True

        def answer(self, work) -> None:
            try:
                got = work()
            except KeyError:
                self.json(404, {"error": "No existe"})
            except (ValueError, OSError, git.GitError) as exc:
                self.json(400, {"error": str(exc)})
            except (TypeError, AttributeError):  # A list where a text goes.
                self.json(400, {"error": "Petición no válida"})
            else:
                self.reply(200, got[1], got[0]) if isinstance(got, tuple) else self.json(200, got)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if not self.local():
                self.json(403, {"error": "Solo desde este equipo"})
            elif url.path == "/":
                self.reply(200, (paths.DATA / "dashboard" / "index.html").read_bytes(), "text/html")
            elif url.path in _FILES:
                self.reply(200, (paths.DATA / "dashboard" / url.path[1:]).read_bytes(), _FILES[url.path], "max-age=3600" if "font" in url.path else "no-cache")
            elif url.path == "/ping":
                self.json(200, {"flock": __version__})
            elif not url.path.startswith("/api/"):
                self.json(404, {"error": "No existe"})
            elif self.allowed():
                self.answer(lambda: hub.read(url.path, {k: v[0] for k, v in parse_qs(url.query).items()}))

        def do_POST(self) -> None:
            size = self.headers.get("Content-Length") or "0"
            if not (size.isascii() and size.isdigit()) or "Transfer-Encoding" in self.headers:  # A negative one would wait for ever.
                self.close_connection = True
                self.json(400, {"error": "Petición no válida"})
                return
            size = int(size)
            if size > MAX_BODY:
                for _ in range(min(size, 20 * MAX_BODY) // 65536 + 1):  # A browser only reads the answer after sending it all.
                    if not self.rfile.read(min(65536, size)) or (size := size - 65536) <= 0:
                        break
                self.close_connection = True
                self.json(413, {"error": "El mensaje es demasiado largo"})
                return
            raw, path = self.rfile.read(size), urlsplit(self.path).path
            if path == "/api/enter":
                got = hub.enter(self.headers.get("X-Flock-Ticket") or "") if self.local() else None
                self.json(200 if got else 403, got or {"error": "Esta dirección ya se ha usado. Pide otra con: flk dashboard"})
            elif path != "/api/action":
                self.json(404, {"error": "No existe"})
            elif self.allowed():
                def work():
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError("Petición no válida")
                    try:
                        return {"ok": True, **hub.act(body)}
                    except KeyError as exc:
                        raise ValueError(f"Falta {exc}") from exc
                self.answer(work)

    return Handler


def trial_handler(hub: Hub):
    class Trial(_Base):
        policy = "frame-ancestors http://127.0.0.1:* http://localhost:*; form-action 'none'"

        def do_GET(self) -> None:
            file = hub.trial_file(urlsplit(self.path).path) if self.local() else None
            if file:
                self.reply(200, file.read_bytes(), _PAGE[file.suffix.lower()])
            else:
                self.json(404, {"error": "No existe"})

    return Trial


def _listen(port: int, make) -> Server | None:
    for candidate in range(port, port + 20):
        try:
            return Server(("127.0.0.1", candidate), make)
        except OSError:
            continue
    return None


def running() -> str | None:
    """The address of the panel that is already open, if there is one."""
    saved = io.read_json(paths.user_home() / "panel.json", {}) or {}
    if not proc.alive(saved.get("pid")):
        return None
    try:
        with _open(f"{saved['url']}/ping", timeout=2) as answer:
            return saved["url"] if "flock" in json.loads(answer.read()) else None
    except (OSError, ValueError, KeyError, HTTPException):
        return None


def _another_ticket() -> str:
    """Ask the panel that is already open for one. Only this person can read the token in panel.json."""
    saved = io.read_json(paths.user_home() / "panel.json", {}) or {}
    try:
        with _open(Request(f"{saved['url']}/api/action", b'{"action": "ticket"}', {"X-Flock-Token": saved["token"]}), timeout=5) as answer:
            return json.loads(answer.read())["ticket"]
    except (OSError, ValueError, KeyError, HTTPException):
        return ""  # A panel from before there were tickets: its page needs none.


def _address(url: str, ticket: str, project: str) -> str:
    """After the #, so that it is never sent nor written in a log."""
    return f"{url}/#{f'k={ticket}' if ticket else ''}/{project}"


def serve(session: Session | None, *, port: int = 8765, open_browser: bool = True) -> int:
    project = projects.register(session.root) if session else ""
    if url := running():
        print(f"El panel ya está abierto: {_address(url, _another_ticket(), project)}")
        if open_browser:
            webbrowser.open(_address(url, _another_ticket(), project))
        return exit_codes.PASS
    hub = Hub(session)
    server = _listen(port, handler(hub))
    if server is None:
        raise ValueError(f"No hay ningún puerto libre entre {port} y {port + 19}")
    trials = _listen(server.server_port + 100, trial_handler(hub))
    if trials:
        hub.trial = trials.server_port
        threading.Thread(target=trials.serve_forever, daemon=True).start()
    threading.Thread(target=hub.keep_quota_fresh, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    io.write_json(paths.user_home() / "panel.json", {"url": url, "pid": os.getpid(), "token": hub.token})  # Written with 0600.
    print(f"Panel de Flock: {_address(url, hub.ticket(), project)}\nEsa dirección sirve una vez. Para otro navegador: flk dashboard\nCiérralo con Ctrl+C. Los equipos siguen trabajando.", flush=True)
    if open_browser:
        webbrowser.open(_address(url, hub.ticket(), project))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        (paths.user_home() / "panel.json").unlink(missing_ok=True)
    return exit_codes.PASS
