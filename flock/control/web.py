"""The local dashboard: static files, one state endpoint and one action endpoint.

It listens on 127.0.0.1 only. Other websites cannot use it: the Host header must be local (DNS rebinding)
and every API call needs a token that only this page receives (CSRF).
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import socket
import threading
import time
import webbrowser

from flock.budget import probes
from flock.budget.quota import Quota
from flock.common import config as cfg, exit_codes, git, paths
from flock.control.session import Session

_FILES = {"/app.css": "text/css", "/app.js": "text/javascript", "/mark.svg": "image/svg+xml",
          "/fonts/schibsted-grotesk-latin-wght-normal.woff2": "font/woff2", "/fonts/jetbrains-mono-latin-wght-normal.woff2": "font/woff2"}


class Panel:
    def __init__(self, session: Session):
        self.session, self.quota, self.token = session, Quota(session.config), secrets.token_urlsafe(24)

    def state(self) -> dict:
        snap = self.session.snapshot()
        lanes: dict[str, list] = {}
        if snap["run"]:
            store, run_id = self.session.store, snap["run"]["id"]
            for t in store.all("SELECT ts, task_id, duration_s, outcome FROM turns WHERE run_id=? AND kind='worker' ORDER BY id", run_id):
                lanes.setdefault(t["task_id"], []).append(
                    {"kind": "turn", "start": t["ts"] - t["duration_s"], "end": t["ts"], "outcome": t["outcome"]})
            for g in store.all("SELECT ts, task_id, verdict, result FROM gates WHERE run_id=? ORDER BY id", run_id):
                took = g["result"].get("duration_s") or 0
                lanes.setdefault(g["task_id"], []).append(
                    {"kind": "check", "start": g["ts"] - took, "end": g["ts"], "outcome": g["verdict"]})
        for t in snap["tasks"]:
            t["lane"] = sorted(lanes.get(t["id"], []), key=lambda s: s["start"])
        return {**snap, "quota": self.quota.snapshot()}

    def act(self, body: dict) -> None:
        s, action = self.session, body.get("action")
        if action == "start":
            s.start(str(body["goal"]))
        elif action == "answer":
            s.answer(str(body["text"]), str(body["id"]))
        elif action == "send":
            s.send(str(body["to"]), str(body["text"]), urgent=bool(body.get("urgent")))
        elif action == "level":
            if body["level"] not in cfg.LEVELS:
                raise ValueError("Nivel desconocido")
            s.set_level(body["level"])
        elif action == "change":
            s.change_task(str(body["key"]), kind=body.get("kind"), difficulty=body.get("difficulty"))
        elif action == "cancel":
            s.cancel_task(str(body["key"]))
        elif action == "stop":
            s.stop()
            return
        elif action == "quota":
            probes.refresh(self.quota)
            return
        else:
            raise ValueError("Acción desconocida")
        s.ensure_supervisor()

    def keep_quota_fresh(self) -> None:
        every = float(self.session.config["quota"]["refresh_s"])
        while True:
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


def handler(panel: Panel):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:
            pass

        def reply(self, code: int, body: bytes, kind: str = "application/json", cache: str = "no-store") -> None:
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8" if not kind.startswith("font") else kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            # Lanes set their position with element styles through the DOM, which CSP allows.
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
                                                        "img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def json(self, code: int, data) -> None:
            self.reply(code, json.dumps(data, ensure_ascii=False).encode())

        def local(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def allowed(self) -> bool:
            if not self.local() or not secrets.compare_digest(self.headers.get("X-Flock-Token") or "", panel.token):
                self.json(403, {"error": "Recarga la página: el panel se ha reiniciado"})
                return False
            return True

        def do_GET(self) -> None:
            path = self.path.partition("?")[0]
            if not self.local():
                self.json(403, {"error": "Solo desde este equipo"})
            elif path == "/":
                page = (paths.DATA / "dashboard" / "index.html").read_text(encoding="utf-8").replace("{{token}}", panel.token)
                self.reply(200, page.encode(), "text/html")
            elif path in _FILES:
                self.reply(200, (paths.DATA / "dashboard" / path[1:]).read_bytes(), _FILES[path], "max-age=3600" if "font" in path else "no-cache")
            elif path == "/api/state":
                if self.allowed():
                    self.json(200, panel.state())
            else:
                self.json(404, {"error": "No existe"})

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(size, 200_000))
            if self.path != "/api/action" or not self.allowed():
                return
            try:
                panel.act(json.loads(raw))
                self.json(200, {"ok": True})
            except (ValueError, KeyError, git.GitError) as exc:
                self.json(400, {"error": str(exc)})

    return Handler


def serve(session: Session, *, port: int = 8765, open_browser: bool = True) -> int:
    panel = Panel(session)
    server = None
    for candidate in range(port, port + 20):  # Another project may already have its panel open.
        try:
            server = Server(("127.0.0.1", candidate), handler(panel))
            break
        except OSError:
            continue
    if server is None:
        raise ValueError(f"No hay ningún puerto libre entre {port} y {port + 19}")
    threading.Thread(target=panel.keep_quota_fresh, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Panel de {session.root.name}: {url}\nCiérralo con Ctrl+C. El equipo sigue trabajando.", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return exit_codes.PASS
