"""Prueba Flock sin gastar tokens: crea un proyecto temporal con agentes simulados, y abre su ventana y el panel.

    python examples/demo.py [--port 8765] [--no-open]
    python examples/demo.py --several      # además, otros ocho proyectos en situaciones distintas
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FLOCK_HOME"] = str(Path(tempfile.mkdtemp(prefix="flock-demo-")) / "home")

from flock.common import config, git, io, paths  # noqa: E402
from flock.control import mail, projects, view, web  # noqa: E402
from flock.control.session import Session  # noqa: E402


def reply(summary, status="done", question=None, messages=()):
    return {"status": status, "summary": summary, "question": question, "messages": list(messages), "preview": None}


def task(key, title, what, scope, after=()):
    return {"key": key, "title": title, "what": what, "acceptance": [], "scope": scope, "depends_on": list(after),
            "verify": [["python", "-c", f"import {key}"]], "kind": "general", "difficulty": "normal", "role": None, "packs": [], "preview": None}


PLAN = {"summary": "Reservas de pistas de pádel para el club", "questions": [], "interfaces": ["reservas.huecos(fecha: date) -> dict[int, list[int]], horas libres por pista. La hace reservas"], "tasks": [
    task("reservas", "Reglas de reserva", "Calcula los huecos libres de cada pista y evita dos reservas a la misma hora.", ["reservas.py"]),
    task("avisos", "Avisos por correo", "Prepara el aviso de confirmación y el recordatorio del día anterior.", ["avisos.py"]),
    task("tarifas", "Tarifas y descuentos", "Precio por franja horaria, con descuento para socios.", ["tarifas.py"]),
    task("panel", "Panel del club", "Lista las reservas del día con su precio y permite cancelarlas.", ["panel.py"], ["reservas", "tarifas"])]}

RULES = [
    {"match": "Goal:", "sleep": 2, "reply": PLAN},
    {"match": "Task: reservas", "sleep": 9, "write": {"reservas.py": "PISTAS = 4\n"}, "usage": [18400, 12100, 2300],
     "reply": reply("huecos(fecha) devuelve las horas libres por pista y reservar() rechaza las repetidas.")},
    {"match": "did not pass", "sleep": 6, "write": {"tarifas.py": "SOCIO = 0.8\n"}, "usage": [21900, 19000, 900],
     "reply": reply("precio(hora, socio) aplica un 20% de descuento a los socios.")},
    {"match": "Task: tarifas", "sleep": 5, "write": {"tarifas.py": "SOCIO = 1 / 0\n"}, "usage": [15200, 11800, 1700], "reply": reply("Tarifas listas.")},
    {"match": "answer from human", "sleep": 5, "write": {"avisos.py": "HORAS = 24\n"}, "reply": reply("recordatorio(reserva) avisa el día anterior.")},
    {"match": "Task: avisos", "sleep": 6, "usage": [14100, 11800, 600], "reply": reply("", "question", {
        "text": "¿Con cuánta antelación aviso de una reserva?", "options": ["24 horas antes", "La misma mañana", "No enviar recordatorio"]})},
    {"match": "Task: panel", "sleep": 40, "usage": [22300, 16400, 3100], "write": {"panel.py": "import reservas, tarifas\n"}, "reply": reply("Panel con las reservas del día.")}]


def several(base: Path) -> None:
    """Projects frozen in the situations that a panel must make clear at a glance. Nothing runs in them."""
    now, hour = time.time(), 3600

    def project(name: str) -> Session:
        root = base / name
        root.mkdir()
        git.run(root, "init", "-q", "-b", "main")
        git.run(root, "config", "user.email", "demo@example.com")
        git.run(root, "config", "user.name", "Demo")
        (root / "README.md").write_text(f"# {name}\n", encoding="utf-8")
        git.commit_all(root, "inicio")
        projects.register(root)
        return Session(root)

    def job(s: Session, goal: str, tasks: list[tuple], *, status="running", began=2 * hour, ended=None, level="L1", summary=None) -> str:
        """tasks: (key, title, kind, status, account, step or summary, [(minutes ago, minutes, 'turn' or 'check', outcome)])"""
        specs = [{**task(k, title, what=f"{title}. {goal}", scope=[f"{k}/"]), "kind": kind} for k, title, kind, *_ in tasks]
        run = s.start(goal, level=level, plan={"summary": goal, "tasks": specs, "questions": []})
        s.store.update("runs", run, status=status, created_at=now - began, finished_at=now - ended if ended else None, summary=summary)
        s.store.execute("UPDATE events SET ts=? WHERE run_id=?", now - began, run)
        for (key, _, _, state, account, text, spans) in tasks:
            t = s.store.find_task(run, key)
            s.store.update("tasks", t["id"], status=state, account=account, model="gemini-4-neon-high" if account else None, started_at=now - spans[-1][0] * 60 if spans else None,
                           **({"step": text} if state in ("running", "checking") else {"reason": text} if state in ("failed", "waiting_human", "waiting_mail") else {"summary": text}))
            for ago, minutes, kind, outcome in spans:
                end = now - ago * 60 + minutes * 60
                if kind == "turn":
                    s.store.insert("turns", ts=end, run_id=run, task_id=t["id"], kind="worker", account=account, tool="mock", model="gemini-4-neon-high", billing="subscription",
                                   input=int(minutes * 210_000), cached=int(minutes * 180_000), output=int(minutes * 4_000), duration_s=minutes * 60, outcome=outcome)
                else:
                    s.store.insert("gates", ts=end, run_id=run, task_id=t["id"], gate="verify", verdict=outcome, result={"summary": "3 comandos", "duration_s": minutes * 60})
        return run

    s = project("informe-energia")
    job(s, "Un informe sobre el consumo eléctrico de Granada entre 2015 y 2025, con gráficos y conclusiones", [
        ("datos", "Limpiar los datos de consumo", "data", "done", "antigravity", "10 años, 3 huecos rellenados", [(95, 14, "turn", "none"), (81, 1, "check", "PASS")]),
        ("analisis", "Tendencias y estacionalidad", "data", "waiting_human", "antigravity", "¿Incluyo 2020?", [(70, 22, "turn", "none")]),
        ("redaccion", "Redactar el informe", "docs", "pending", None, "", [])])
    t = s.store.find_task(s.store.last_run()["id"], "analisis")
    mail.ask_human(s.store, run_id=t["run_id"], kind="worker", task_id=t["id"], sender="analisis", options=["Incluirlo con una nota", "Dejarlo fuera", "Mostrar las dos versiones"],
                   text="2020 fue atípico por el confinamiento: el consumo comercial cayó un 31%. Si lo incluyo, la tendencia baja; si no, sube. ¿Qué hago?")
    s = project("web-clinica-dental")
    run = job(s, "La web de una clínica dental con cita previa y ficha de cada tratamiento", [
        ("portada", "Portada y tratamientos", "frontend", "done", "antigravity", "Portada, 6 tratamientos y contacto", [(160, 25, "turn", "none"), (135, 4, "check", "FAIL"), (130, 12, "turn", "none"), (118, 4, "check", "PASS")]),
        ("citas", "Reserva de citas", "backend", "done", "codex", "Reservas sin solapes, con recordatorio", [(158, 31, "turn", "none"), (127, 2, "check", "PASS")])], status="review", began=3 * hour,
        summary="- portada: Portada, 6 tratamientos y contacto\n- citas: Reservas sin solapes, con recordatorio\n14 archivos cambiados, +1204 −36")
    mail.ask_human(s.store, run_id=run, kind="merge", options=["fusionar", "ahora no"], text=f"Trabajo listo en la rama flock/{run}/main.\n- portada: Portada, 6 tratamientos y contacto\n"
                   "- citas: Reservas sin solapes, con recordatorio\n14 archivos cambiados, +1204 −36\nFusiona en main o escribe qué cambiarías.")
    s.start("Traducir la web al inglés y al alemán", plan={"summary": "Traducciones", "tasks": [task("idiomas", "Textos en inglés y alemán", "x", ["i18n/"])], "questions": []})
    s.start("Un panel para que recepción vea las citas del día", plan={"summary": "Panel", "tasks": [task("recepcion", "Citas del día", "x", ["admin/"])], "questions": []})
    s = project("api-inventario")
    job(s, "Pasar la API de inventario de Flask a FastAPI sin cambiar ninguna respuesta", [
        ("modelos", "Modelos y validación", "backend", "done", "codex", "42 modelos equivalentes", [(52, 11, "turn", "none"), (41, 2, "check", "PASS")]),
        ("rutas", "Rutas y errores", "backend", "running", "codex", "run_command: pytest tests/contract -q", [(38, 9, "turn", "none"), (29, 3, "check", "FAIL")]),
        ("pruebas", "Comparar las dos versiones", "tests", "checking", "antigravity", "comprobando verify", [(30, 16, "turn", "none")])], began=hour, level="L2")
    s = project("notas-de-voz")
    job(s, "Un script que transcriba notas de voz y saque tareas pendientes", [
        ("transcribir", "Transcripción local", "general", "ready", "antigravity", "", [(300, 20, "turn", "interrupted")])], status="paused", began=6 * hour)
    s = project("migracion-del-sistema-de-facturacion-heredado-a-la-nueva-plataforma-contable-2026")
    run = job(s, "Migrar la facturación heredada a la plataforma contable nueva, conservando la numeración, los rectificativos, los recargos y el histórico de los últimos diez ejercicios", [
        ("esquema", "Esquema equivalente y tabla de correspondencias entre los 214 campos heredados y los nuevos", "data", "failed", "codex", "No pasa las comprobaciones tras 4 intentos", [(240, 28, "turn", "none"), (212, 5, "check", "FAIL"), (200, 30, "turn", "none"), (170, 5, "check", "FAIL")]),
        ("rectificativos", "Rectificativos", "backend", "waiting_human", "antigravity", "Una credencial en config/legacy.ini", [(150, 12, "turn", "none"), (138, 1, "check", "ABORT")])], began=5 * hour)
    mail.alert(s.store, run_id=run, sender="rectificativos", text="rectificativos ha roto una regla de seguridad. No se ha guardado nada en Git.\nguard.secret config/legacy.ini:14 posible contraseña de base de datos")
    s = project("tfg-latex")
    job(s, "Corregir la bibliografía y unificar las figuras del trabajo de fin de grado", [
        ("bibliografia", "Referencias completas", "docs", "done", "antigravity", "87 referencias, 6 corregidas", [(1500, 9, "turn", "none"), (1491, 1, "check", "PASS")])], status="merged", began=26 * hour, ended=25 * hour, summary="- bibliografia: 87 referencias, 6 corregidas")
    s = project("bot-telegram")
    run = s.start("Un bot de Telegram que avise de los exámenes")
    s.store.update("runs", run, status="failed", finished_at=now - 3 * hour, created_at=now - 3.1 * hour, summary="No se pudo planificar: antigravity: la cuenta ha cerrado la sesión")
    project("carpeta-nueva")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--approve", action="store_true", help="aprueba el plan sin preguntar")
    p.add_argument("--several", action="store_true", help="añade otros proyectos en situaciones distintas")
    a = p.parse_args()
    root = paths.user_home().parent / "club-de-padel"
    root.mkdir()
    script = root.parent / "script.json"
    script.write_text(json.dumps(RULES), encoding="utf-8")
    now, env = time.time(), {"FLOCK_MOCK_SCRIPT": str(script)}

    def window(name, used, hours):
        return {"name": name, "used_pct": used, "hours": hours, "set_at": io.iso(now), "resets_at": io.iso(now + hours * 1800)}
    config.save(paths.user_config(), {
        "accounts": {"codex": {"tool": "mock", "env": env, "quota": "manual", "windows": [window("5h", 38, 5), window("7d", 21, 168)]},
                     "antigravity": {"tool": "mock", "env": env, "quota": "manual", "windows": [window("5h", 92, 5), window("7d", 55, 168)]}},
        "work": {"general": {"normal": ["codex/mock@medium", "antigravity/mock@medium"]}}, "limits": {"max_parallel": 3}})
    config.update(paths.user_config(), {"accounts": {"codex": {"max_parallel": 3}}})
    os.chdir(root)
    git.run(root, "init", "-q", "-b", "main")
    session = Session.here(create=True)
    session.start("Reservas de pistas de pádel para el club", level="L2" if a.approve else "L1")
    session.ensure_supervisor()
    if not a.no_open and (said := view.open_window(session, session.store.last_run()["id"])):
        print(said)
    if a.several:
        several(root.parent)
    return web.serve(session, port=a.port, open_browser=not a.no_open)


if __name__ == "__main__":
    raise SystemExit(main())
