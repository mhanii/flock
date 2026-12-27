"""Terminal views of a run: a live feed that can answer questions, and a status table."""
from __future__ import annotations

import re
import time

from flock.common import exit_codes, io, ui
from flock.control import mail
from flock.control.session import Session
from flock.control.store import ACTIVE_RUN

STATUS = {
    "pending": ("espera a otra tarea", "dim"), "ready": ("en cola", "dim"), "running": ("trabajando", "cyan"),
    "to_check": ("en cola de revisión", "dim"), "checking": ("comprobando", "blue"), "approved": ("lista para integrar", "blue"),
    "integrating": ("integrando", "blue"), "waiting_mail": ("espera a otro agente", "yellow"),
    "waiting_human": ("te espera a ti", "yellow"), "done": ("terminada", "green"), "failed": ("sin terminar", "red"),
    "cancelled": ("cancelada", "dim")}
RUN_STATUS = {"planning": "planificando", "awaiting_plan": "esperando tu aprobación", "running": "en marcha",
              "review": "listo para fusionar", "paused": "en pausa", "queued": "en cola", "merged": "fusionado", "done": "terminado", "failed": "no terminó",
              "cancelled": "cancelado"}
_STYLE = {"done": "green", "failed": "red", "error": "red", "blocker": "red", "question": "yellow", "quota": "yellow",
          "account": "yellow", "budget": "yellow", "turn": "cyan", "gate": "dim", "fyi": "dim"}


def spending(spent: dict) -> str:
    cached = f" ({100 * spent['cached'] / spent['input']:.0f}% en caché)" if spent["input"] else ""
    money = f" · {spent['usd']:.2f} USD" if spent["usd"] else ""
    return f"{spent['turns']} turnos · {io.human_tokens(spent['input'])} entrada{cached} · {io.human_tokens(spent['output'])} salida{money}"


def status(session: Session) -> str:
    snap = session.snapshot(events=0)
    run = snap["run"]
    if not run:
        return "Todavía no hay ningún trabajo. Empieza con: flk run \"...\""
    lines = [ui.paint(io.clip(run["title"] or run["goal"], 100), "bold"),
             f"{RUN_STATUS[run['status']]} · {run['level']} · {spending(snap['spent'])}"]
    if run["status"] in ("planning", "running") and not snap["supervisor"]:
        lines.append(ui.paint("El supervisor está parado. Continúa con: flk resume", "yellow"))
    if run["status"] == "paused":
        lines.append(ui.paint("Continúa con: flk resume", "yellow"))
    if run["status"] == "failed" and run["summary"]:
        lines.append(io.clip(run["summary"], 400))
    rows = []
    for t in snap["tasks"]:
        text, style = STATUS[t["status"]]
        detail = t["step"] if t["status"] in ("running", "checking") else t["reason"] if t["status"] != "done" else t["summary"]
        rows.append([t["key"], ui.paint(text, style), t["account"] or "", io.human_tokens((t["usage"] or {}).get("input")), io.clip(detail, 70)])
    if rows:
        lines += ["", ui.table(rows, ["TAREA", "ESTADO", "CUENTA", "TOKENS", "DETALLE"])]
    for q in snap["questions"]:
        lines += ["", render_question(q)]
    if snap["queue"]:
        lines += ["", "En cola:", *(f"  {r['id']}  {io.clip(r['title'], 80)}" for r in snap["queue"])]
    return "\n".join(lines)


def render_question(q: dict) -> str:
    head = ui.paint("ALERTA" if q["type"] == "blocker" else "Pregunta", "bold", "red" if q["type"] == "blocker" else "yellow")
    options = "".join(f"\n  {o}" if re.match(r"\d+\. ", o) else f"\n  {n}. {o}" for n, o in enumerate(q["options"], 1))
    who = f" · de {q['sender']}" if q.get("sender") not in (None, "", "flock") else ""  # What an agent asks must not pass for a question of Flock.
    return f"{head} {ui.paint(q['id'] + who, 'dim')}\n{q['text']}{options}"


def follow(session: Session, *, since: int | None = None) -> int:
    """Print events until the work ends or needs someone. Asks in place when there is a terminal."""
    store, run = session.store, session.store.last_run()
    if not run:
        raise ValueError("No hay ningún trabajo que seguir")
    last = since if since is not None else (store.one("SELECT MAX(id) n FROM events")["n"] or 0)
    seen: set[str] = set()
    learned = False
    try:
        while True:
            for e in store.all("SELECT * FROM events WHERE id>? AND (run_id=? OR run_id IS NULL) ORDER BY id", last, run["id"]):
                last = e["id"]
                if e["kind"] in ("question", "blocker", "answer"):
                    continue
                stamp = ui.paint(time.strftime("%H:%M:%S", time.localtime(e["ts"])), "dim")
                print(f"{stamp}  {ui.paint(ui.plain(e['text']), *([_STYLE[e['kind']]] if e['kind'] in _STYLE else []))}", flush=True)
            for q in mail.open_questions(store, run["id"]):
                if q["id"] in seen:
                    continue
                seen.add(q["id"])
                print("\n" + render_question(q), flush=True)
                if not ui.interactive():
                    print(f"\nResponde con: flk answer {q['id']} \"...\"")
                    return exit_codes.STALLED
                hint = "número, texto libre o intro para decidir luego" if q["options"] else "respuesta, o intro para confirmar"
                ui.forget_typed()
                reply = input(ui.paint(f"{hint} › ", "cyan")).strip()
                if q["type"] == "blocker":
                    reply = reply or "visto"
                if reply:
                    try:
                        session.answer(reply, q["id"])
                    except ValueError as exc:  # Somebody answered it in another window while this one was waiting.
                        print(f"{exc}. Se sigue con esa.")
                    session.ensure_supervisor()
                elif q["kind"] == "merge":
                    print("El trabajo queda listo. Fusiona cuando quieras con: flk merge")
                    return exit_codes.PASS
                print()
            run = store.run(run["id"])
            if run["status"] == "paused":
                print("\nEn pausa. Continúa con: flk resume")
                return exit_codes.PASS
            if run["status"] not in ACTIVE_RUN:
                if ui.interactive() and (session.learning() or learned):  # Once more when it ends: what it proposes has just been written.
                    learned = session.learning()
                    if learned and not store.supervisor_alive():
                        session.ensure_supervisor()
                    time.sleep(0.3)
                    continue
                print("\n" + ui.paint(f"{RUN_STATUS[run['status']].capitalize()}.", "bold"), spending(store.spent(run["id"])))
                return {"merged": exit_codes.PASS, "done": exit_codes.PASS, "cancelled": exit_codes.ABORTED}.get(run["status"], exit_codes.FAIL)
            if run["status"] in ("planning", "running") and not store.supervisor_alive():
                session.ensure_supervisor()
            time.sleep(0.3)
    except KeyboardInterrupt:
        print("\nEl equipo sigue trabajando en segundo plano. Vuelve con: flk watch · páralo con: flk stop")
        return exit_codes.PASS


def wait(session: Session, timeout_s: float) -> int:
    """Block until a person or an orchestrator has something to do. Costs an outside agent no tokens."""
    deadline, store = time.time() + timeout_s, session.store
    while time.time() < deadline:
        run = store.last_run()
        if not run:
            raise ValueError("No hay ningún trabajo abierto")
        questions = mail.open_questions(store, run["id"])
        if questions:
            print("\n\n".join(render_question(q) for q in questions))
            return exit_codes.STALLED
        notes = [m for m in store.all("SELECT * FROM messages WHERE run_id=? AND recipient='human' AND delivered_at IS NULL "
                                      "AND type NOT IN ('question','blocker')", run["id"])]
        for m in notes:
            store.update("messages", m["id"], delivered_at=time.time())
        if notes:
            print(mail.render(notes))
            if run["status"] in ACTIVE_RUN:
                return exit_codes.PASS
        if run["status"] == "paused":
            print("En pausa. Continúa con: flk resume")
            return exit_codes.STALLED
        if run["status"] not in ACTIVE_RUN:
            print(f"{RUN_STATUS[run['status']]}\n{run['summary'] or ''}")
            return exit_codes.PASS if run["status"] in ("merged", "done") else exit_codes.FAIL
        if run["status"] in ("planning", "running") and not store.supervisor_alive():
            session.ensure_supervisor()
        time.sleep(0.5)
    print("Sin novedades: el equipo sigue trabajando.")
    return exit_codes.PASS
