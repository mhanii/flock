"""What a pane shows: one agent at work, live, and a line to write to it.

It reads what the engine already keeps: the log of each turn, the checks and the mail. Nothing depends on it.
"""
from __future__ import annotations

from collections import deque
import shutil
import time

from flock.adapters import registry, streams
from flock.common import config as cfg, exit_codes, io, ui
from flock.control import console, mail, windows
from flock.control.session import Session
from flock.control.store import ACTIVE_RUN
from flock.verify import context

POLL = 0.25
BACKLOG = 300  # Lines of what happened before the pane was opened.
WHO = {"plan": "Planificador", "size": "Planificador", "direction": "Dirección visual", "prototype": "Prototipos", "review": "Revisor", "learn": "Aprendizaje"}
_END = {"quota": "La cuenta ha llegado a su límite", "auth": "La cuenta no tiene la sesión iniciada", "timeout": "Se acabó su tiempo",
        "interrupted": "Turno interrumpido", "cli_missing": "Su programa no está instalado", "unknown": "El turno falló"}
_SHOWN = ("gate", "done", "failed", "error", "nudge", "quota", "account", "conflict", "skipped", "review", "cancel", "plan", "direction", "size", "retry", "echo", "fresh", "learn")
_REPLY = {"done": ("Terminado", "green"), "question": ("Pregunta", "yellow"), "waiting": ("Espera a otro agente", "yellow"), "blocked": ("No puede seguir", "red")}


def role(task: dict, session: Session) -> str:
    """The role that the plan gave it or, without one, the kind of work."""
    found = context.load_role(task["role"], session.root)
    return found["title"] if found else cfg.kind_title(session.config, task["kind"])


def title(session: Session, run_id: str, lane: str) -> str:
    if lane == windows.TEAM:
        return f"Flock · {session.root.name}"
    if lane == windows.FLOCK:
        last = session.store.one("SELECT kind FROM chats WHERE run_id=? AND kind!='worker' ORDER BY id DESC LIMIT 1", run_id)
        return WHO.get(last["kind"] if last else "plan", "Flock").upper()
    task = session.store.find_task(run_id, lane)
    return f"{role(task, session).upper()} · {task['key']}" if task else lane


# ------------------------------------------------------------------ one agent
def answer(text: str, data: dict | None = None) -> list[str]:
    """The final answer of an agent is JSON for Flock. A person reads it better like this."""
    data = data or (io.find_json_object(text) if "{" in text else None)
    if not data:
        return ui.plain(text).strip().splitlines()
    out = ui.plain(text.partition("{")[0]).replace("```json", "").strip().splitlines()

    def add(line, *style) -> None:
        out.extend(ui.paint(part, *style) for part in ui.plain(str(line)).splitlines())
    if "status" in data and "summary" in data:
        words, color = _REPLY.get(data["status"], (str(data["status"]), "bold"))
        if data["status"] != "question":  # The question itself is shown with its options when it opens.
            add(f"{words}. {data['summary'] or ''}", color)
        for m in data.get("messages") or []:
            if isinstance(m, dict):
                add(f"→ {m.get('to')}: {m.get('text')}", "cyan")
    elif "tasks" in data:
        add(data.get("summary") or "", "bold")
        for n, t in enumerate(data["tasks"], 1):
            if isinstance(t, dict):
                add(f"{n}. {t.get('key')}: {t.get('title')}")
    elif "verdict" in data:
        fine = data["verdict"] == "PASS"
        add(f"{'Aprobado' if fine else 'Pide cambios'}. {data.get('summary') or ''}", "green" if fine else "yellow")
        for i in data.get("issues") or []:
            if isinstance(i, dict):
                add(f"- {i.get('severity')} {i.get('file') or ''} {i.get('message')}")
    elif "size" in data:
        add(f"{'Cambio pequeño' if data['size'] == 'small' else 'Proceso completo'}. {data.get('why') or ''}".strip())
    else:
        add(data.get("summary") or "Respuesta recibida")
    return out


class Chat:
    """One turn of an agent, read from its log as the CLI writes it."""

    def __init__(self, row: dict):
        self.row, self.at, self.rest, self.said = row, row["log_from"] or 0, b"", ""
        self.parser = streams.PARSERS[registry.get(row["tool"])["stream"]]()
        self.over = False

    def read(self, row: dict) -> list[str]:
        """New lines since the last time. `row` is its state now: it is read before the log, so an ended turn is read whole."""
        out: list[str] = []
        try:
            with open(row["log"], "rb") as log:
                log.seek(self.at)
                new = log.read(row["log_to"] - self.at if row["log_to"] else -1)
        except (OSError, TypeError):
            new = b""
        self.at += len(new)
        *whole, self.rest = (self.rest + new).split(b"\n")
        for raw in whole:
            out += self._line(raw.decode("utf-8", errors="replace"))
        if row["ended_at"]:
            self.over = True
            if self.rest:
                out += self._line(self.rest.decode("utf-8", errors="replace"))
            if not self.said and self.parser.out.structured:
                out += answer("", self.parser.out.structured)
            if row["outcome"] != "none":
                out.append(ui.paint(_END.get(row["outcome"], row["outcome"]), "yellow" if row["outcome"] in ("interrupted", "quota") else "red"))
        return out

    def _line(self, line: str) -> list[str]:
        try:
            step = self.parser.feed(line)
        except Exception:  # An event that nobody expected. The engine deals with it: here it is only not shown.
            return []
        if type(self.parser) is streams.Stream:  # A tool that only prints text.
            return [ui.plain(line)] if line.strip() else []
        out = []
        if (text := self.parser.out.text) and text != self.said:
            self.said = text
            out += answer(text)
        if step:
            out.append(ui.paint(f"  › {ui.plain(step)}", "dim"))
        return out


class Feed:
    """Everything that happens in one lane, in order."""

    def __init__(self, session: Session, run_id: str, lane: str):
        self.session, self.store, self.run_id, self.lane = session, session.store, run_id, lane
        self.chats: list[Chat] = []
        self.chat = self.event = 0
        self.mail, self.status = 0.0, ""

    def _task(self) -> dict | None:
        return None if self.lane == windows.FLOCK else self.store.find_task(self.run_id, self.lane)

    def poll(self) -> list[str]:
        out, task = [], self._task()
        mine = "kind!='worker'" if task is None else "kind='worker' AND task_id=?"
        args = () if task is None else (task["id"],)
        if task:
            for m in self.store.all("SELECT * FROM messages WHERE run_id=? AND recipient=? AND delivered_at>? ORDER BY delivered_at", self.run_id, task["key"], self.mail):
                self.mail = m["delivered_at"]
                out += [ui.paint(f"← {'tú' if m['sender'] == mail.HUMAN else m['sender']}: {ui.plain(m['text'])}", "cyan")]
        for row in self.store.all(f"SELECT * FROM chats WHERE run_id=? AND id>? AND {mine} ORDER BY id", self.run_id, self.chat, *args):
            self.chat = row["id"]
            out += self._events(task, row["started_at"])
            self.chats.append(Chat(row))
            who = f"{WHO.get(row['kind'], 'Turno')}" + (f" de {t['key']}" if row["task_id"] and task is None and (t := self.store.task(row["task_id"])) else "")
            out.append(ui.paint(f"── {who} · {row['account']}{'/' + row['model'] if row['model'] else ''} ──", "bold"))
        several = sum(not c.over for c in self.chats) > 1
        for chat in [c for c in self.chats if not c.over]:
            row = self.store.one("SELECT * FROM chats WHERE id=?", chat.row["id"])
            lines = chat.read(row)
            out += [f"{ui.paint(str(n), 'dim')} {line}" for line in lines for n in [self.chats.index(chat) + 1]] if several else lines
        out += self._events(task)
        if task and task["status"] != self.status:
            self.status = task["status"]
            question = next((q for q in mail.open_questions(self.store, self.run_id) if q["task_id"] == task["id"]), None)
            if self.status == "waiting_human" and question:
                out += ui.plain(console.render_question(question), keep_color=True).splitlines()
        return out

    def _events(self, task: dict | None, before: float = float("inf")) -> list[str]:
        out, where = [], "task_id IS NULL" if task is None else "task_id=?"
        for e in self.store.all(f"SELECT * FROM events WHERE run_id=? AND id>? AND ts<? AND {where} ORDER BY id", self.run_id, self.event, before, *([task["id"]] if task else [])):
            self.event = e["id"]
            if e["kind"] in _SHOWN:
                good = e["kind"] == "done" or e["kind"] == "gate" and " PASS" in e["text"]
                out.append(ui.paint(f"  {'✓' if good else '·'} {ui.plain(e['text'])}", "green" if good else "red" if e["kind"] in ("failed", "error") else "yellow" if " FAIL" in e["text"] else "dim"))
        return out

    def state(self) -> str:
        """For the line at the bottom: who it is, what it is doing and for how long."""
        name, task = title(self.session, self.run_id, self.lane), self._task()
        busy = [c for c in self.chats if not c.over]
        since = f" {io.human_duration(time.time() - min(c.row['started_at'] for c in busy))}" if busy else ""
        doing = (console.STATUS[task["status"]][0] if task else "trabajando" if busy else "en espera") + since
        return f"{name} · {doing}"


def write_to(session: Session, run_id: str, lane: str, text: str) -> str:
    """What the person writes in a pane. Returns what to tell them."""
    text = text.strip()
    urgent, words = text.startswith("!"), text.lstrip("!").strip()
    if not words:
        return ""
    store = session.store
    task = None if lane in (windows.TEAM, windows.FLOCK) else store.find_task(run_id, lane)
    question = next((q for q in mail.open_questions(store, run_id) if (q["task_id"] == task["id"] if task else True)), None)
    if task is None and words.startswith("@"):  # From the pane of the team: "@api usa SQLite".
        lane, _, words = words[1:].partition(" ")
        question, task = None, lane
        if not words.strip():
            raise ValueError(f"Falta el mensaje: @{lane} ...")
    if question and not urgent:
        done = session.answer(words, question["id"])
        said = f"Respondido: {done['answer'] if 'answer' in done else words}"
    elif task is None:
        raise ValueError("No hay ninguna pregunta abierta. Para escribir a un agente: @nombre mensaje")
    else:
        session.send(lane, words, urgent=urgent)
        said = "Interrumpe su turno para leerlo" if urgent else "Lo leerá en su próximo turno. Con ! delante, le interrumpes"
    session.ensure_supervisor()
    return said


# ------------------------------------------------------------------ the team
def team(session: Session, run_id: str, width: int) -> list[str]:
    snap = session.snapshot(run_id, events=0)
    run = snap["run"]
    lines = [ui.paint(io.clip(ui.plain(run["title"] or run["goal"]), width), "bold"), *ui.wrap(f"{console.RUN_STATUS[run['status']]} · {run['level']} · {console.spending(snap['spent'])}", width)]
    if run["status"] in ("planning", "running") and not snap["supervisor"]:
        lines.append(ui.paint("El supervisor está parado: flk resume", "yellow"))
    for t in snap["tasks"]:
        words, style = console.STATUS[t["status"]]
        detail = t["step"] if t["status"] in ("running", "checking", "integrating") else t["summary"] if t["status"] == "done" else t["reason"]
        lines += ["", io.clip(f"{role(t, session).upper()} · {t['key']}", width),
                  "  " + ui.paint(io.clip(words + (f" · {t['account']}" if t["account"] else ""), width - 2), style)]
        if detail := ui.plain(detail).strip():
            lines.append("  " + ui.paint(io.clip(detail.splitlines()[0], width - 2), "dim"))
    for q in snap["questions"]:
        lines += ["", *ui.wrap(ui.plain(console.render_question(q), keep_color=True), width)]
    return lines


# ------------------------------------------------------------------ on the screen
class Screen:
    """Output that scrolls above two fixed lines: the state and what the person is writing."""

    def __init__(self, keep: int = BACKLOG):
        self.size, self.last = None, deque(maxlen=keep)

    @staticmethod
    def _erase() -> str:
        return "\r\x1b[1A\x1b[J"

    def draw(self, lines: list[str], state: str, typed: str, hint: str) -> None:
        size = shutil.get_terminal_size()
        text = self._erase() if self.size else f"\x1b[2J\x1b[{size.lines};1H"  # From the bottom, like a chat.
        if self.size not in (None, size):  # What was drawn has been wrapped in another way: start again.
            text, lines = f"\x1b[2J\x1b[3J\x1b[{size.lines};1H", [*self.last, *lines]
            self.last.clear()
        self.size, hint = size, ui.plain(hint).replace("\n", " ")
        self.last.extend(lines)
        width, state = max(10, size.columns - 1), ui.plain(state).replace("\n", " ")
        shown = typed.replace("\n", " ")
        shown = "…" + shown[-(width - 4):] if len(shown) > width - 3 else shown
        text += "".join(f"{part}\x1b[K\n" for line in lines for part in ui.wrap(ui.plain(line, keep_color=True), width))
        text += ui.paint(io.clip(state, width).ljust(width), "reverse") + "\x1b[K\n" + ui.paint("› ", "cyan") + (shown or ui.paint(io.clip(hint, width - 3), "dim")) + "\x1b[K"
        if not shown:
            text += "\r\x1b[2C"
        ui.draw(text)

    def page(self, lines: list[str], typed: str, hint: str) -> None:
        """A whole page that is drawn again in the same place."""
        size = shutil.get_terminal_size()
        width, room = max(10, size.columns - 1), max(1, size.lines - 2)
        lines, hint = [ui.plain(line, keep_color=True) for line in lines], ui.plain(hint).replace("\n", " ")
        lines = lines if len(lines) <= room else [*lines[:room - 1], ui.paint(f"… {len(lines) - room + 1} líneas más: agranda la ventana, o flk status", "dim")]
        shown = typed.replace("\n", " ")[-(width - 3):]
        ui.draw("\x1b[H" + "".join(f"{line}\x1b[K\n" for line in lines) + "\x1b[J" + f"\x1b[{size.lines};1H" + ui.paint("› ", "cyan")
                + (shown or ui.paint(io.clip(hint, width - 3), "dim") + "\r\x1b[2C"))


def follow(session: Session, run_id: str, lane: str) -> int:
    """Show a lane until the person closes it. Without a terminal, until the job ends."""
    if lane not in (windows.TEAM, windows.FLOCK) and not session.store.find_task(run_id, lane):
        names = ", ".join(t["key"] for t in session.store.tasks(run_id))
        raise ValueError(f"No existe '{lane}'. Agentes: {names or 'ninguno todavía'}")
    if not ui.interactive():
        return _print(session, run_id, lane)
    closed = session.store.meta(f"view:{run_id}")
    grid, feed, screen, prompt = Grid(session, run_id), Feed(session, run_id, lane), Screen(), ui.Prompt()
    notice, until, before, first = "", 0.0, None, True
    hint = "aquí respondes cuando te pregunte" if lane == windows.FLOCK else "escríbele aquí; con ! delante, le interrumpes"
    with ui.keys():
        try:
            while session.store.meta(f"view:{run_id}") == closed:
                active = session.store.run(run_id)["status"] in ACTIVE_RUN
                over = "" if active else "El trabajo ha terminado. Intro cierra " + ("todo" if lane == windows.TEAM else "este recuadro")
                try:
                    if lane == windows.TEAM:
                        grid.grow()
                        now = team(session, run_id, max(10, shutil.get_terminal_size().columns - 1)), prompt.text, notice or over or "responde aquí, o @agente mensaje", shutil.get_terminal_size()
                        if now != before:
                            screen.page(*now[:3])
                            before = now
                    else:
                        lines = feed.poll()
                        now = feed.state(), prompt.text, notice or over or hint, shutil.get_terminal_size()
                        if lines or now != before:
                            screen.draw(lines[-BACKLOG:] if first else lines, *now[:3])
                            before = now
                    first = False
                except OSError as exc:  # The database is busy, or the folder is being moved. It is only a view.
                    notice, until = str(exc), time.time() + 5
                typed = prompt.read(POLL)
                if typed is not None:
                    if not typed.strip() and not active:
                        if lane == windows.TEAM:
                            session.store.meta(f"view:{run_id}", io.new_id())
                        return exit_codes.PASS
                    try:
                        notice = write_to(session, run_id, lane, typed)
                    except ValueError as exc:
                        notice = str(exc)
                    until = time.time() + 6
                if notice and time.time() > until:
                    notice = ""
        except KeyboardInterrupt:
            pass
    print()
    return exit_codes.PASS


def _print(session: Session, run_id: str, lane: str) -> int:
    if lane == windows.TEAM:
        print("\n".join(team(session, run_id, 100)))
        return exit_codes.PASS
    feed = Feed(session, run_id, lane)
    while True:
        active = session.store.run(run_id)["status"] in ACTIVE_RUN and session.store.supervisor_alive()
        for line in feed.poll():
            print(line, flush=True)
        if not active:
            return exit_codes.PASS
        time.sleep(POLL)


class Grid:
    """The panes of a job. The pane of the team opens the others when it is known who works, so a closed window stays closed."""

    def __init__(self, session: Session, run_id: str):
        self.session, self.run_id, self.opened = session, run_id, []

    def open(self) -> str:
        """Open the window. Returns why it could not, or ''."""
        lanes = [windows.TEAM, windows.FLOCK]
        return self._show(windows.divide(lanes), lanes)

    def grow(self) -> None:
        if self.session.store.run(self.run_id)["status"] in ("planning", "awaiting_plan"):
            return  # The plan can still change.
        new = [t["key"] for t in self.session.store.tasks(self.run_id) if t["key"] not in self.opened]
        if new:
            self._show(windows.divide(new, len(self.opened)), new)
            self.opened += new

    def _show(self, steps: list[tuple], lanes: list[str]) -> str:
        try:
            windows.show(self.session.root, self.run_id, steps, {n: title(self.session, self.run_id, n) for n in lanes})
        except (OSError, ValueError) as exc:
            return str(exc)
        return ""


def open_window(session: Session, run_id: str) -> str:
    """Show the team of a job in its own window. Returns what to tell the person."""
    if reason := windows.why_not(session.config):
        return "" if reason == "está apagada" else f"Sin ventana de agentes: {reason}."
    if reason := Grid(session, run_id).open():
        return f"No se pudo abrir la ventana de agentes: {reason}"
    return "Se abre una ventana con un recuadro por agente. Puedes cerrarla: el trabajo sigue. Vuelve a ella con: flk view"
