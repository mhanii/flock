"""Prueba Flock sin gastar tokens: crea un proyecto temporal con agentes simulados y abre el panel.

    python examples/demo.py [--port 8765] [--no-open]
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
from flock.control import web  # noqa: E402
from flock.control.session import Session  # noqa: E402


def reply(summary, status="done", question=None, messages=()):
    return {"status": status, "summary": summary, "question": question, "messages": list(messages), "preview": None}


def task(key, title, what, scope, after=()):
    return {"key": key, "title": title, "what": what, "acceptance": [], "scope": scope, "depends_on": list(after),
            "verify": [["python", "-c", f"import {key}"]], "kind": "general", "difficulty": "normal", "role": None, "packs": [], "preview": None}


PLAN = {"summary": "Reservas de pistas de pádel para el club", "questions": [], "tasks": [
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


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--approve", action="store_true", help="aprueba el plan sin preguntar")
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
    return web.serve(session, port=a.port, open_browser=not a.no_open)


if __name__ == "__main__":
    raise SystemExit(main())
