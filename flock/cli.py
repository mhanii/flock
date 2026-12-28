"""flk: the command line. Everything a person or another agent can do to a team goes through here."""
from __future__ import annotations

import argparse
from contextlib import closing
import difflib
import errno
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import traceback

from flock import __version__
from flock.common import config as cfg, exit_codes, git, io, paths, ui

EPILOG = """\
Lo habitual:
  flk config                     cuentas, quién hace qué, autonomía y packs
  flk run "una API de notas"     planifica, te pide permiso y construye
  flk view                       la ventana con cada agente trabajando
  flk status · flk dashboard     cómo va
  flk send api "usa SQLite"      habla con un agente (--urgent para interrumpirlo)
  flk merge                      lleva el resultado a tu rama
"""


def _root() -> Path | None:
    """The project here, if there is one. What needs none works in a folder that was deleted, or without Git."""
    try:
        return git.toplevel(Path.cwd())
    except OSError:
        return None


def _why_not() -> str:
    """Why there is no project here, when `flk init` is not the answer."""
    try:
        cwd = Path.cwd()
    except OSError:
        return "La carpeta en la que estás ya no existe o no se puede abrir. Entra en otra con cd y repite"
    if not shutil.which("git"):
        return "Falta Git. Instala Git 2.31 o posterior y repite"
    said = git.run(cwd, "--version", check=False)
    number = re.search(r"(\d+)\.(\d+)", said.stdout)
    if said.returncode or not number:
        return f"Git no funciona: {io.clip(said.stderr or said.stdout, 300)}"
    if (int(number[1]), int(number[2])) < (2, 31):
        return f"Tu Git es el {number[0]} y hace falta el 2.31 o posterior. Actualízalo y repite"
    found = git.run(cwd, "rev-parse", "--git-dir", check=False)
    if not found.returncode or "not a git repository (or any" in found.stderr:
        return ""
    if order := re.search(r"git config --global --add safe\.directory .+", found.stderr):
        return f"Git no abre este repositorio porque la carpeta es de otro usuario. Si te fías de lo que hay dentro, ejecuta: {order[0]}"
    return f"Git no puede abrir este repositorio: {io.clip(found.stderr, 300)}"


def _session(create: bool = False):
    from flock.control.session import Session
    root = _root()
    if root is None:
        if why := _why_not():
            raise ValueError(why)
        cwd = Path.cwd()
        if create and (cwd == cwd.parent or cwd == Path.home().resolve()):  # Everything the person has would be the project.
            raise ValueError(f"{cwd} no puede ser un proyecto: contiene todo lo demás. Crea una carpeta y repite dentro: mkdir mi-proyecto && cd mi-proyecto")
    elif not (root / ".git").exists() and git.out(root, "rev-parse", "--is-bare-repository") == "true":
        raise ValueError(f"{root} es un repositorio sin archivos de trabajo (bare). Haz una copia y repite dentro: git clone {shlex.quote(str(root))}")
    return Session.here(create=create)


def _text(value: str) -> str:
    """'-' reads the text from standard input, for long prompts."""
    return sys.stdin.read() if value == "-" else value


def _plan_file(name: str) -> dict:
    try:
        plan = json.loads(sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, IsADirectoryError) as exc:
        raise ValueError(f"No puedo leer el plan: no existe el archivo '{name}'") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"No puedo leer el plan {name}: no es JSON válido (línea {exc.lineno}, columna {exc.colno})") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"No puedo leer el plan {name}: guárdalo con la codificación UTF-8") from exc
    except (OSError, RecursionError) as exc:
        raise ValueError(f"No puedo leer el plan {name}: {exc}") from exc
    if not isinstance(plan, dict):
        raise ValueError(f"No puedo leer el plan {name}: debe ser un objeto JSON con summary y tasks")
    return plan


# ------------------------------------------------------------------ work
def _commands(texts: list[str]) -> list[list[str]]:
    from flock.verify import commands
    return [commands.normalize(commands.split(text)) for text in texts]


def cmd_run(a) -> int:
    from flock.control import console
    if not paths.user_config().is_file():
        if not ui.interactive():
            raise ValueError("Falta la configuración inicial: flk config")
        from flock.setup import menu
        menu.first_time()
    goal = _text(a.goal) if a.goal else ""
    if not goal and a.plan is None and ui.interactive():
        goal = ui.ask("¿Qué quieres construir?").strip()
    if not goal.strip() and a.plan is None:
        raise ValueError("Di qué quieres construir: flk run \"...\"")
    plan = None if a.plan is None else _plan_file(a.plan)
    if a.rounds is not None and not cfg.is_rounds(a.rounds):
        raise ValueError("--rounds debe ser un número del 1 al 10")
    if a.budget is not None and not 0 <= a.budget < float("inf"):
        raise ValueError("--budget debe ser un número en USD, de 0 en adelante")
    single = None
    if a.single:
        single = {"key": "tarea", "title": io.clip(goal, 70), "what": goal, "verify": _commands(a.verify),
                  "role": a.role, "packs": a.pack, "kind": _kind(a.kind), "difficulty": "advanced" if a.advanced else "normal"}
    if sum((a.small, a.full, a.single, plan is not None)) > 1:
        raise ValueError("Elige solo una: --small, --full, --plan o --single")
    if not a.single and (a.kind or a.advanced or a.role or a.pack or a.verify):  # The planner decides them.
        raise ValueError("--kind, --advanced, --role, --pack y --verify solo valen con --single. Sin ella, dilo en el objetivo")
    s = _session(create=True)  # Only now: an order that is rejected must not turn the folder into a repository.
    if dirty := s.uncommitted():
        print(ui.paint(f"Aviso: {len(dirty)} archivo(s) sin confirmar en Git. Los agentes no los verán.", "yellow"))
    since = s.store.one("SELECT MAX(id) n FROM events")["n"] or 0
    run_id = s.start(goal or str(plan.get("summary", "")), level=a.level, budget=a.budget, plan=plan, single=single, rounds=a.rounds,
                     size="small" if a.small else "full" if a.full else None)
    s.ensure_supervisor()
    if s.store.run(run_id)["status"] == "queued":
        print(f"En cola ({run_id}): empieza solo cuando se cierre el trabajo abierto. Míralo con: flk queue")
        return exit_codes.PASS
    if not a.no_gui:
        from flock.control import view
        if said := view.open_window(s, run_id):
            print(ui.paint(said, "dim"))
    if a.detach:
        print("En marcha. Síguelo con: flk watch")
        return exit_codes.PASS
    return console.follow(s, since=since)


def cmd_spawn(a) -> int:
    from flock.control import plan as plans
    spec = {"key": a.key, "what": _text(a.what), "role": a.role, "packs": a.pack, "scope": a.scope, "verify": _commands(a.verify),
            "depends_on": a.after, "route": a.route, "kind": _kind(a.kind), "difficulty": "advanced" if a.advanced else "normal"}
    if not re.search(r"\w", a.key) or not spec["what"].strip():
        raise ValueError('Falta su nombre o qué debe hacer: flk spawn api "la API de reservas"')
    s = _session(create=True)  # Only now: an order that is rejected must not turn the folder into a repository.
    s.spawn(spec, level=a.level)
    s.ensure_supervisor()
    print(f"{plans.safe_key(a.key)} en marcha. Síguelo con: flk watch")
    return exit_codes.PASS


def cmd_watch(a) -> int:
    from flock.control import console
    return console.follow(_session())


def cmd_view(a) -> int:
    if a.home:  # The terminal that opens the panes may have another environment.
        os.environ["FLOCK_HOME"] = a.home
    from flock.control import view
    s = _session()
    run = s.store.run(a.run) if a.run else s.store.last_run()
    if a.run and not run:
        raise ValueError(f"No existe el trabajo '{a.run}'. Los últimos: {', '.join(r['id'] for r in s.store.all('SELECT id FROM runs ORDER BY created_at DESC LIMIT 5')) or 'ninguno'}")
    if not run:
        raise ValueError("Todavía no hay ningún trabajo. Empieza con: flk run \"...\"")
    if a.key:
        return view.follow(s, run["id"], a.key)
    s.config["view"]["window"] = True  # They are asking for it.
    print(view.open_window(s, run["id"]) or "La ventana está apagada en esta terminal (FLOCK_NO_GUI)")
    return exit_codes.PASS


def cmd_wait(a) -> int:
    from flock.control import console
    return console.wait(_session(), io.parse_duration(a.timeout))


def cmd_status(a) -> int:
    from flock.control import console
    s = _session()
    print(json.dumps(s.snapshot(), ensure_ascii=False, indent=2) if a.json else console.status(s))
    return exit_codes.PASS


def cmd_resume(a) -> int:
    print(_session().resume())
    return exit_codes.PASS


def cmd_pause(a) -> int:
    _session().pause()
    print("En pausa. Nada se pierde. Continúa con: flk resume")
    return exit_codes.PASS


def cmd_queue(a) -> int:
    s = _session()
    if a.action != "list":
        if not a.id and s.store.queue():
            raise ValueError(f"Falta decir cuál: flk queue {a.action} TRABAJO. Su nombre sale en la primera columna de: flk queue")
        if a.id:
            s.queued(a.id, a.action)
    rows = [[r["id"], io.clip(r["title"], 80)] for r in s.store.queue()]
    print(ui.table(rows, ["TRABAJO", "QUÉ"]) if rows else "No hay nada en cola")
    return exit_codes.PASS


def cmd_supervise(a) -> int:
    _session().supervise()
    return exit_codes.PASS


def cmd_stop(a) -> int:
    run = _session().stop()
    print(f"Cancelado. Los cambios siguen en las ramas flock/{run['id']}/*. Para reabrirlo: flk resume. Para borrarlos: flk clean")
    return exit_codes.PASS


def cmd_cancel(a) -> int:
    _session().cancel_task(a.key)
    print(f"{a.key} cancelada")
    return exit_codes.PASS


def cmd_merge(a) -> int:
    s = _session()
    run = s.store.active_run()
    sha = s.merge()
    print(f"Fusionado en {run['base_branch']} ({sha[:8]}).")
    if s.learning():
        print("Miro si hay algo que aprender de tus correcciones. Lo verás en: flk learn")
    return exit_codes.PASS


def cmd_size(a) -> int:
    s = _session()
    print(s.set_size(a.size))
    s.ensure_supervisor()
    return exit_codes.PASS


def cmd_level(a) -> int:
    s = _session()
    s.set_level(a.level)
    s.ensure_supervisor()
    print(f"Nivel {a.level}, desde ahora.")
    return exit_codes.PASS


def cmd_clean(a) -> int:
    from flock.control.engine import clean_run
    from flock.control.store import ACTIVE_RUN
    if a.all:
        return _clean_all(a)
    s = _session()
    runs = [r for r in s.store.all("SELECT * FROM runs") if r["status"] not in (*ACTIVE_RUN, "queued")]
    for run in runs:
        clean_run(s.store, s.root, run)
    left = [b.strip("* +") for b in git.out(s.root, "branch", "--list", "flock/*").splitlines()]
    left = [b for b in left if not any(b.startswith(f"flock/{r['id']}/") for r in s.store.all("SELECT * FROM runs") if r["status"] in ACTIVE_RUN)]
    if left and (a.yes or ui.interactive() and ui.confirm(f"¿Borrar también {len(left)} rama(s) con trabajo sin fusionar?", False)):
        git.run(s.root, "branch", "-D", *left)
        left = []
    print("Limpio." if not left else f"Quedan {len(left)} ramas con trabajo sin fusionar: {', '.join(left[:6])}")
    return exit_codes.PASS


def _clean_all(a) -> int:
    """The folders of closed jobs in every project. Unmerged branches stay: they are only looked at project by project."""
    from flock.control import projects
    from flock.control.engine import clean_run
    from flock.control.session import Session
    from flock.control.store import ACTIVE_RUN
    kept = {paths.worktrees_dir(Path(p["path"])).name for p in projects.listing()}
    for p in projects.listing():
        if not p["here"]:
            print(f"{p['name']}: no encuentro su carpeta, se queda como está")
            continue
        s = Session(Path(p["path"]))
        closed = [r for r in s.store.all("SELECT * FROM runs") if r["status"] not in (*ACTIVE_RUN, "queued") and r["worktree"]]
        for run in closed:
            clean_run(s.store, s.root, run)
        s.close()
        print(f"{p['name']}: {len(closed)} trabajo(s) cerrados, carpetas borradas" if closed else f"{p['name']}: nada que limpiar")
    base = paths.user_home() / "worktrees"
    if others := sorted(d.name for d in base.iterdir() if d.is_dir() and d.name not in kept) if base.is_dir() else []:
        print(f"Carpetas de proyectos que no conozco, en {base}. Míralas antes de borrarlas a mano: {', '.join(others)}")
    return exit_codes.PASS


# ------------------------------------------------------------------ talking
def cmd_send(a) -> int:
    s = _session()
    s.send(a.to, _text(a.text), urgent=a.urgent, type=a.type)
    s.ensure_supervisor()
    print("Entregado: interrumpe su turno." if a.urgent else "Entregado: lo leerá en su próximo turno.")
    return exit_codes.PASS


def cmd_answer(a) -> int:
    from flock.control import mail
    s = _session()
    if a.command == "answer" and not a.words:
        raise ValueError('Falta la respuesta: flk answer "...". Para aprobar: flk ok')
    words = list(a.words)
    known = {q["id"] for q in mail.open_questions(s.store)}
    ident = words.pop(0) if words and (words[0] in known or f"m-{words[0]}" in known) else None
    if ident is None and words and re.fullmatch(r"m-[0-9a-z]+", words[0]):
        raise ValueError(f"La pregunta {words[0]} no existe o ya está respondida. Mira las abiertas con: flk status")
    if a.command == "ack" and not ident:  # Not to a question: nobody has answered it.
        alerts = [q["id"] for q in mail.alerts(s.store)]
        if not alerts:
            raise ValueError("No hay ninguna alerta que confirmar")
        ident = alerts[0] if len(alerts) == 1 else None
    question = s.answer(_text(" ".join(words)) if words else a.default, ident)
    s.ensure_supervisor()
    print(f"Respondido a {question['sender']}: {question['answer']}")
    return exit_codes.PASS


def cmd_timer(a) -> int:
    from flock.control import mail
    s = _session()
    if a.when == "list":
        rows = [[t["id"], io.human_duration(t["due_at"] - time.time()), t["recipient"], t["text"]]
                for t in s.store.all("SELECT * FROM timers ORDER BY due_at")]
        print(ui.table(rows, ["ID", "FALTA", "PARA", "TEXTO"]) if rows else "No hay temporizadores")
        return exit_codes.PASS
    if a.when == "cancel":
        if not a.text:
            raise ValueError("Falta decir cuál: flk timer cancel ID, o all. Su ID sale en: flk timer list")
        gone = s.store.execute("DELETE FROM timers WHERE id=? OR ?='all'", a.text, a.text)
        if not gone and a.text != "all":
            raise ValueError(f"No existe el temporizador '{a.text}'. Los que hay: flk timer list")
        print(f"{gone} temporizador(es) cancelado(s)")
        return exit_codes.PASS
    if not (a.text or "").strip():
        raise ValueError("Falta el texto: flk timer 30m \"revisa el alcance\"")
    run, delay = s.store.active_run(), io.parse_duration(a.when)
    if delay > 366 * 86400:
        raise ValueError("Un temporizador puede esperar un año como máximo")
    names = {t["key"] for t in s.store.tasks(run["id"])} if run else set()
    if missing := [n for n in (n.strip().lstrip("@").lower() for n in a.to.split(",")) if n not in names | mail.RESERVED]:
        raise ValueError(f"No existe '{missing[0]}'. Agentes: {', '.join(sorted(names)) or 'ninguno, no hay ningún trabajo abierto'}")
    ident = mail.add_timer(s.store, run_id=run["id"] if run else None, to=a.to, text=a.text, delay_s=delay, urgent=a.urgent)
    s.ensure_supervisor()
    print(f"Temporizador {ident} en {a.when} para {a.to}")
    return exit_codes.PASS


def cmd_learn(a) -> int:
    from flock.control import lessons, mail
    s = _session()
    if a.action == "now":
        s.learn_now()
        print("Miro tus correcciones. Si hay algo que aprender, te lo propongo aquí: flk learn")
        return exit_codes.PASS
    if a.action == "remove":
        if a.number is None:
            raise ValueError("Falta el número: flk learn remove 2")
        print(f"Quitada: {lessons.remove(s.store, a.number)['rule']}")
        return exit_codes.PASS
    rows = [[str(r["id"]), r["rule"], "código" if r["check"] else "aviso", r["why"]] for r in lessons.read(s.store)]
    print(ui.table(rows, ["N", "REGLA", "CÓMO", "POR QUÉ"]) if rows else "Todavía no hay reglas aprendidas en este proyecto")
    from flock.control import console
    for q in mail.open_questions(s.store):
        if q["kind"] == lessons.KIND:
            print("\n" + console.render_question(q))
    return exit_codes.PASS


def cmd_diff(a) -> int:
    s = _session()
    run = s.store.last_run()
    if not run:
        raise ValueError("No hay ningún trabajo")
    def between(branch: str) -> int:
        if not git.ok(s.root, "rev-parse", "--verify", "--quiet", f"{branch}^{{commit}}"):
            raise ValueError("Las ramas de ese trabajo ya se borraron. Si lo fusionaste, sus cambios están en tu historial: git log")
        return subprocess.run(["git", "diff", f"{run['base_sha']}...{branch}"], cwd=s.root).returncode
    if not a.key:
        return between(run["branch"])
    t = s.store.find_task(run["id"], a.key)
    if not t or not t["branch"]:
        raise ValueError(f"'{a.key}' todavía no tiene cambios" if t else s.no_task(a.key, run))
    if t["worktree"] and Path(t["worktree"]).is_dir():
        git.run(Path(t["worktree"]), "add", "--intent-to-add", "--all", check=False)
        base = t["base_sha"] if s.store.meta(f"merged:{t['id']}") != "1" else git.out(s.root, "merge-base", run["base_sha"], t["branch"])
        return subprocess.run(["git", "diff", base], cwd=t["worktree"]).returncode
    return between(t["branch"])


def cmd_logs(a) -> int:
    s = _session()
    run = s.store.last_run()
    task = run and s.store.find_task(run["id"], a.key)
    folder = paths.state_dir(s.root) / "runs" / (run["id"] if run else "") / (task["key"] if task else a.key)
    logs = sorted((p for p in folder.glob("*.log") if a.checks == ("_" in p.stem)), key=lambda p: p.stat().st_mtime) if folder.is_dir() else []
    if not logs:
        if not task:
            raise ValueError(s.no_task(a.key, run) if run else "No hay ningún trabajo")
        raise ValueError(f"'{a.key}' todavía no tiene registros" + (" de comprobaciones" if a.checks else ""))
    print(ui.paint(str(logs[-1]), "dim"))
    print(logs[-1].read_text(encoding="utf-8", errors="replace"))
    return exit_codes.PASS


# ------------------------------------------------------------------ accounts, quota, models
def _quota():
    from flock.budget.quota import Quota
    return Quota(cfg.load(_root()))


def cmd_quota(a) -> int:
    if a.action == "set":
        return _quota_set(a)
    if any(v is not None for v in (a.used, a.resets, a.hours, a.limit_tokens, a.mode)):
        raise ValueError("Para escribir la cuota: flk quota set CUENTA --used 40 --resets 3d")
    from flock.budget import probes
    q = _quota()
    try:
        probes.refresh(q, max_age_s=0 if a.refresh else 300)
        snap = [e for e in q.snapshot() if a.account in (None, e["account"])]
    finally:
        q.close()
    if a.account is not None and not snap:
        raise ValueError(_no_account(a.account))
    if a.json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return exit_codes.PASS
    rows = []
    for e in snap:
        if not e["enabled"]:
            continue
        for n, w in enumerate(e["windows"] or [None]):
            head = [ui.paint(e["account"], "bold") if n == 0 else "", e["mode"] if n == 0 else ""]
            if w is None:
                rows.append([*head, "", ui.paint(io.clip(e["error"] or "sin datos", 60), "yellow"), ""])
                continue
            left = f"en {io.human_duration(w['resets_at'] - time.time())}" if w["resets_at"] else ""
            pool = "" if w["pool"] == "default" else f"{w['pool']} "
            rows.append([*head, pool + w["window"], f"{ui.bar(w['used_pct'])} {w['used_pct']:>3.0f}%" + (" (antiguo)" if w["stale"] else ""), left])
        for b in e["breakers"]:
            rows.append(["", "", b["pool"], ui.paint("pausada por el proveedor", "red"), f"en {io.human_duration(b['cooldown_until'] - time.time())}"])
    print(ui.table(rows, ["CUENTA", "MODO", "LÍMITE", "USADO", "SE REINICIA"]) if rows else _none_active(a.account))
    return exit_codes.PASS


def _no_account(name: str) -> str:
    return f"No existe la cuenta '{name}'. Las que hay: flk accounts"


def _none_active(name: str | None) -> str:
    return f"{name} está desactivada. Actívala con: flk accounts enable {name}" if name else "No hay cuentas activas. Ejecuta: flk config"


def _quota_set(a) -> int:
    from flock.adapters import registry
    if not a.account:
        raise ValueError("Falta la cuenta: flk quota set CUENTA --used 40 --resets 3d")
    data = cfg.read(paths.user_config())
    account = _accounts(data).get(a.account)
    if account is None:
        raise ValueError(_no_account(a.account))
    _check_accounts({a.account: account})
    values = any(v is not None for v in (a.used, a.resets, a.hours, a.limit_tokens))
    if not values and not a.mode:
        raise ValueError(f"Falta decir cuánto: flk quota set {a.account} --used 40 --resets 3d")
    if a.used is not None and not 0 <= a.used <= 100:
        raise ValueError("--used es un porcentaje, de 0 a 100")
    if a.hours is not None and not a.hours > 0 or a.limit_tokens is not None and a.limit_tokens <= 0:
        raise ValueError("--hours y --limit-tokens deben ser mayores que 0")
    if a.hours is not None and a.hours > 8784 or a.resets and io.parse_duration(a.resets) > 8784 * 3600:
        raise ValueError("--hours y --resets no pueden pasar de un año")
    pools = ["default", *(p["name"] for p in registry.get(account["tool"]).get("pools") or [])]
    if a.pool not in pools:
        raise ValueError(f"{a.account} no tiene el grupo de modelos '{a.pool}'. Puede ser: {', '.join(pools)}")
    if not a.window.strip():
        raise ValueError("--window es el nombre del límite, p. ej. semana")
    if not values:
        account["quota"] = a.mode
        cfg.save(paths.user_config(), data, cfg.HEADER)
        print(f"{a.account}: modo {a.mode}")
        return exit_codes.PASS
    windows = account.setdefault("windows", [])
    old = next((w for w in windows if w.get("name") == a.window and w.get("pool", "default") == a.pool), None)
    new = {**(old or {}), "name": a.window, "pool": a.pool, "set_at": io.utc_now()}
    if a.used is not None:
        new["used_pct"] = a.used
    if a.resets:
        new["resets_at"] = io.iso(time.time() + io.parse_duration(a.resets))
    if a.hours:
        new["hours"] = a.hours
    if a.limit_tokens:
        new["limit_tokens"] = a.limit_tokens
    if old is None:
        windows.append(new)
    else:  # In its place: the comments of the file go with each one.
        old.update(new)
    account["quota"] = a.mode or ("hybrid" if account.get("quota", "auto") != "manual" else "manual")
    cfg.save(paths.user_config(), data, cfg.HEADER)
    print(f"{a.account}: {a.window} al {new.get('used_pct', 0)}%, modo {account['quota']}")
    return exit_codes.PASS


def _accounts(data: dict) -> dict:
    """The accounts of a file that may be written by hand."""
    accounts = data.setdefault("accounts", {})
    if not isinstance(accounts, dict):
        raise ValueError(f"accounts es una tabla: escribe [accounts] en {paths.user_config()}")
    return accounts


def _tool(account) -> dict | None:
    from flock.adapters import registry
    return registry.manifests().get(account.get("tool")) if isinstance(account, dict) else None


def _check_accounts(accounts: dict) -> None:
    from flock.adapters import registry
    cfg.check_accounts(accounts)
    for name, account in accounts.items():
        if not _tool(account):
            raise ValueError(f"La cuenta {name} no tiene una herramienta conocida. Escribe en {paths.user_config()} una de estas: "
                             f"{', '.join(registry.manifests())}. O quítala: flk accounts remove {name}")


def cmd_accounts(a) -> int:
    from flock.setup import detect, menu
    data = cfg.read(paths.user_config())
    accounts = _accounts(data)
    if a.action == "list":
        rows = [[n, m["title"], "activa" if x.get("enabled", True) else "desactivada", x.get("quota", "auto"), x.get("billing", "subscription")]
                if (m := _tool(x)) else [n, "desconocida", "", "", f"quítala con: flk accounts remove {n}"] for n, x in accounts.items()]
        print(ui.table(rows, ["CUENTA", "HERRAMIENTA", "ESTADO", "CUOTA", "PAGO"]) if rows else "No hay cuentas. Ejecuta: flk config")
        found = [n for n in detect.accounts() if n not in accounts]
        if found:
            print(f"Detectadas sin añadir: {', '.join(found)}. Añádelas con: flk accounts add NOMBRE")
        return exit_codes.PASS
    if not a.name:
        raise ValueError(f"Falta el nombre: flk accounts {a.action} NOMBRE")
    if a.action in ("add", "enable"):
        _check_accounts(accounts)
    if a.action == "add":
        if a.name in accounts:
            raise ValueError(f"Ya hay una cuenta llamada {a.name}. Para entrar otra vez: flk accounts login {a.name}. Para cambiarla: flk config cuentas")
        if not re.fullmatch(r"\w[\w.-]{0,31}", a.name):  # It is written in cuenta/modelo@esfuerzo, and names a folder.
            raise ValueError(f"'{a.name}' no vale como nombre: usa hasta 32 letras, números, puntos y guiones. Por ejemplo: {io.slugify(a.name)}")
        found = detect.accounts()
        if a.name in found and not a.tool:
            accounts[a.name] = found[a.name]
        elif a.tool:
            if not ui.interactive():
                detect.command(a.tool)  # With a terminal, the sign-in says it.
            existed = detect.has_profile(a.name)
            accounts[a.name] = detect.new_account(a.tool, a.name) if a.name != a.tool else {"tool": a.tool}
            if ui.interactive():
                try:
                    problem = detect.sign_in(accounts[a.name], {n: x for n, x in accounts.items() if n != a.name})
                except ValueError:
                    if not existed:
                        detect.discard(a.name)
                    raise
                if problem:
                    if not existed:  # Never throw away a login that was there before.
                        detect.discard(a.name)
                    raise ValueError(f"{problem} No se ha añadido {a.name}. Repite: flk accounts add {a.name} --tool {a.tool}, y entra con otra cuenta "
                                     "o termina antes el inicio de sesión")
        else:
            raise ValueError(f"Indica la herramienta: flk accounts add {a.name} --tool codex")
        if a.api:
            accounts[a.name]["billing"] = "api"
        entry = menu.snapshot({a.name: accounts[a.name]})[a.name]
        print(f"{a.name}: {menu.describe_windows(entry)}")
        if entry["error"]:
            print(f"Todavía no responde. Inicia su sesión con: flk accounts login {a.name}")
        order = menu.join_general(data, a.name, {a.name: entry["models"]})
        print(f"Orden general: {' → '.join(order)}. Cámbialo con: flk config preferencias")
    elif a.name not in accounts:
        raise ValueError(_no_account(a.name))
    elif a.action == "login":
        _check_accounts({a.name: accounts[a.name]})
        if problem := detect.sign_in(accounts[a.name], {n: x for n, x in accounts.items() if n != a.name}):
            raise ValueError(f"{a.name}: {problem} Repite: flk accounts login {a.name}")
        print(f"{a.name}: sesión iniciada.")
        return exit_codes.PASS
    elif a.action == "remove":
        del accounts[a.name]
        menu.leave_work(data, a.name)
    else:
        accounts[a.name]["enabled"] = a.action == "enable"
        general = data.get("work", {}).get("general", {}).get("normal")
        if a.action == "enable" and general and not menu.has_work(data, a.name):  # Or nobody would ever call it.
            models = menu.snapshot({a.name: accounts[a.name]})[a.name]["models"]
            print(f"Orden general: {' → '.join(menu.join_general(data, a.name, {a.name: models}))}. Cámbialo con: flk config preferencias")
    cfg.save(paths.user_config(), data, cfg.HEADER)
    print("Guardado.")
    if a.action in ("remove", "disable"):
        if not any(isinstance(x, dict) and x.get("enabled", True) for x in accounts.values()):
            print("No queda ninguna cuenta activa. Añade o activa una con: flk config")
        try:
            cfg.load(_root())
        except ValueError as exc:
            print(ui.paint(f"Aviso: {exc}", "yellow"))
    return exit_codes.PASS


def cmd_models(a) -> int:
    from flock.budget import probes
    q = _quota()
    try:
        probes.refresh(q, max_age_s=3600)
        found = [e for e in q.snapshot() if a.account in (None, e["account"])]
        if a.account is not None and not found:
            raise ValueError(_no_account(a.account))
        if not any(e["enabled"] for e in found):
            print(_none_active(a.account))
        for e in found:
            if e["enabled"]:
                print(f"{ui.paint(e['account'], 'bold')}: {', '.join(e['models']) or e['error'] or 'usa el modelo de la CLI'}")
    finally:
        q.close()
    return exit_codes.PASS


def cmd_prefer(a) -> int:
    """flk prefer frontend agy/x codex/y@high --advanced"""
    from flock.adapters import registry
    from flock.budget import routing
    from flock.setup import menu
    if not a.kind:
        if a.kind is not None or a.advanced or a.only is not None or a.clear:
            raise ValueError("Di qué trabajo: flk prefer frontend cuenta/modelo. Los que hay: flk prefer")
        print(menu.work_table(cfg.load(_root())))
        return exit_codes.PASS
    config = cfg.load(_root())
    kind = menu.kind_named(a.kind, config)
    if not a.route and a.only is None and not a.clear:
        raise ValueError(f"Di quién, en orden: flk prefer {a.kind} cuenta/modelo cuenta/modelo. Para elegir de una lista: flk config preferencias")
    if a.advanced and kind in cfg.OWN_WORK:
        raise ValueError(f"'{cfg.OWN_WORK[kind]}' no distingue entre normal y avanzado")
    for route in a.route:
        routing.parse(route, config)
    level, other = ("advanced", "normal") if a.advanced else ("normal", "advanced")
    if a.clear and a.route:
        raise ValueError("Elige una: poner un orden, o --clear para volver a los generales")
    own = _own_work(kind)
    if a.only is not None and not a.route and not (own.get(level) or own.get(other)):
        raise ValueError(f"Primero di quién: flk prefer {a.kind} cuenta/modelo {'--only' if a.only else '--any'}")
    if a.clear and own.get(other) and not own.get(level):
        raise ValueError(f"'{a.kind}' solo tiene un orden propio para el trabajo {'normal' if a.advanced else 'avanzado'}. "
                         f"Para quitarlo: flk prefer {a.kind} --clear{'' if a.advanced else ' --advanced'}")
    menu.save_work(kind, level, a.route if a.route or a.clear else None, a.only)
    now = cfg.load(_root())
    print(menu.work_table(now))
    if now["work"].get(kind, {}) != _own_work(kind):
        print(ui.paint("Aviso: guardado, pero en este proyecto cuenta más lo que dice su flock.toml", "yellow"))
    routes = [routing.parse(r, config) for r in a.route]
    for route in routes:
        if "@" in route.model and (efforts := registry.get(route.tool).get("efforts")):
            print(ui.paint(f"Aviso: '{route.model.rpartition('@')[2]}' no es un esfuerzo ({', '.join(efforts)}), así que cuenta como parte del modelo", "yellow"))
    _warn_missing_models(routes)
    return exit_codes.PASS


def _own_work(kind: str) -> dict:
    return cfg.read(paths.user_config()).get("work", {}).get(kind, {})


def _warn_missing_models(routes: list) -> None:
    """Say it now, and not in the middle of a job."""
    from flock.budget import probes
    if not routes:
        return
    q = _quota()
    try:
        probes.refresh(q, max_age_s=3600, only=[r.account for r in routes])
        for r in routes:
            if not q.offers(r.account, r.model):
                print(ui.paint(f"Aviso: {r.account} no tiene {r.model}, así que se saltará. Los que tiene: {', '.join(q.models(r.account))}", "yellow"))
    finally:
        q.close()


def cmd_change(a) -> int:
    s = _session()
    task = s.change_task(a.key, kind=_kind(a.kind), difficulty=a.difficulty and {"avanzado": "advanced"}.get(a.difficulty, a.difficulty), route=a.route)
    print(f"{task['key']}: {cfg.kind_title(s.config, task['kind']).lower()}" + (" avanzado" if task["difficulty"] == "advanced" else "")
          + (f", con {task['route']}" if task["route"] else ""))
    return exit_codes.PASS


def _kind(text: str | None) -> str | None:
    if text is None:
        return None
    from flock.setup import menu
    config = cfg.load(_root())
    kind = menu.kind_named(text, config)
    if kind in cfg.OWN_WORK:
        raise ValueError(f"Una tarea puede ser: {', '.join(t.lower() for t in cfg.kinds(config).values())}")
    return kind


# ------------------------------------------------------------------ setup
def cmd_config(a) -> int:
    from flock.setup import menu, pack_admin
    if a.yes:
        chosen = dict(p.partition("=")[::2] for p in a.pack)
        for name, variant in chosen.items():  # Before anything is saved.
            chosen[name] = variant if variant == "off" else pack_admin.find(name, variant).variant
        only = None if a.accounts is None else [n.strip() for n in a.accounts.split(",") if n.strip()]
        if only == []:
            raise ValueError("--accounts necesita al menos un nombre, p. ej. --accounts codex,claude")
        _check_accounts(_accounts(cfg.read(paths.user_config())))
        menu.automatic(level=a.level, permission=a.permissions, chosen_packs=chosen, only=only)
    elif a.level or a.permissions or a.pack or a.accounts is not None:
        raise ValueError(f"Esas opciones solo valen con --yes: flk {a.command} --yes ...")
    elif not sys.stdin.isatty():
        if not paths.user_config().is_file():
            raise ValueError("El menú necesita una terminal. Sin ella: flk config --yes")
        print(menu.summary(cfg.load(_root())))
        _notices()
    else:
        _notices()
        menu.run(a.section)
    return exit_codes.PASS


def _notices() -> None:
    for text in cfg.notices(_root()):
        print(ui.paint(f"Aviso: {text}", "yellow"))


def cmd_init(a) -> int:
    s = _session(create=True)
    print(f"Proyecto listo en {s.root}")
    if a.hook:
        from flock.guards import hooks
        print(hooks.install(s.root))
    return exit_codes.PASS


def cmd_doctor(a) -> int:
    from flock.setup import doctor
    root = _root()
    return doctor.run(root, _why_not() if root is None else "")


def cmd_pack(a) -> int:
    from flock.setup import pack_admin
    from flock.verify import packs
    project = _root() if a.project else None
    if a.project and project is None:
        raise ValueError(_why_not() or "Esta carpeta no es un proyecto. Ejecuta: flk init")
    if a.action == "list":
        active = cfg.load(_root())["packs"]
        for name, (_, m) in packs.available().items():
            state = m.get("default_variant", "on") if active.get(name) is True else active.get(name) or "off"
            print(f"{ui.paint(name, 'bold')}  {ui.paint(state, 'green' if state != 'off' else 'dim')}  {m['description']}")
            for key, v in m["variants"].items():
                print(f"    {key}: {v['title']}. {v.get('description', '')}")
    elif not a.name:
        raise ValueError(f"Falta el nombre: flk pack {a.action} NOMBRE")
    elif a.action in ("install", "enable"):
        print(f"{a.name} activado ({pack_admin.install(a.name, a.variant, project=project)})")
        if not a.project and (cfg.load(_root())["packs"].get(a.name) or "off") == "off":
            print(f"Pero sigue apagado en este proyecto por su flock.toml. Para activarlo aquí: flk pack enable {a.name} --project")
    else:
        if a.name not in cfg.load(_root())["packs"]:  # One that is gone can still be switched off.
            pack_admin.find(a.name)
        pack_admin.enable(a.name, "off", project=project)
        if not a.project and (cfg.load(_root())["packs"].get(a.name) or "off") != "off":
            print(f"{a.name} desactivado para ti, pero sigue activo en este proyecto por su flock.toml. Para quitarlo aquí: flk pack disable {a.name} --project")
        else:
            print(f"{a.name} desactivado")
    return exit_codes.PASS


def cmd_profile(a) -> int:
    root, found = _root(), cfg.profiles()
    if not a.name:
        now = cfg.load(root)["profile"]
        for name, (_, data) in found.items():
            print(f"{ui.paint(name, 'bold')}{ui.paint('  activo', 'green') if name == now else ''}  {data.get('description', '')}")
        return exit_codes.PASS
    if a.name not in found:
        raise ValueError(f"El perfil '{a.name}' no existe. Hay: {', '.join(found)}")
    if a.project and root is None:
        raise ValueError(_why_not() or "Esta carpeta no es un proyecto. Ejecuta: flk init")
    file = paths.project_config(root) if a.project else paths.user_config()
    before = file.read_bytes() if file.is_file() else None
    cfg.update(file, {"profile": a.name}, "" if a.project else cfg.HEADER)
    try:
        now = cfg.load(root)["profile"]
    except ValueError:  # It does not go with the rest of the settings: leave them as they were.
        file.unlink() if before is None else file.write_bytes(before)
        raise
    print(f"Perfil {a.name} activado {'en este proyecto' if a.project else 'para todo'}")
    if now != a.name:
        print(f"Este proyecto tiene el suyo, {now}, y aquí sigue ese")
    return exit_codes.PASS


def cmd_skill(a) -> int:
    from flock.setup import menu
    targets = {k.split()[0].lower(): v for k, v in menu.SKILL_TARGETS.items()}
    if (target := a.target.lower()) not in targets:
        raise ValueError(f"No conozco '{a.target}'. Puede ser: {', '.join(targets)}")
    print(f"Instalada en {menu.install_skill(targets[target])}")
    return exit_codes.PASS


def cmd_guard(a) -> int:
    from flock.guards import hooks
    if _root() is None:
        raise ValueError(_why_not() or "Esta carpeta no es un repositorio Git: no hay cambios que revisar")
    errors, warnings = hooks.check_staged(Path.cwd())
    for text in warnings:
        print(f"Aviso: {text}", file=sys.stderr)
    if errors:
        print("Commit bloqueado:\n- " + "\n- ".join(errors), file=sys.stderr)
    return exit_codes.FAIL if errors else exit_codes.PASS


def cmd_bus(a) -> int:
    from flock.control import github_bus
    s, text = _session(), _text(a.text)
    if not a.to.strip() or not text.strip():
        raise ValueError('Falta para quién o el texto: flk bus equipo-de-ana "la API ya está"')
    print(github_bus.send(s.store, s.root, s.config, to=a.to, text=text, type=a.type, task=a.task, urgent=a.urgent, issue=a.issue))
    return exit_codes.PASS


def cmd_dashboard(a) -> int:
    from flock.control import web
    if not 0 <= a.port <= 65000:  # It tries the next ones, and another a hundred above for the prototypes. 0: any.
        raise ValueError("--port debe ser un número de 1 a 65000")
    return web.serve(_session() if _root() else None, port=a.port, open_browser=not a.no_open)


# ------------------------------------------------------------------ parser
_SPANISH = {
    "usage: ": "uso: ", "positional arguments": "argumentos", "options": "opciones",
    "show this help message and exit": "enseña esta ayuda", "show program's version number and exit": "enseña la versión",
    "argument %(argument_name)s: %(message)s": "%(argument_name)s: %(message)s",
    "the following arguments are required: %s": "falta: %s",
    "expected one argument": "falta su valor", "expected at least one argument": "falta su valor",
    "invalid %(type)s value: %(value)r": "%(value)r no vale: escribe un número",
    "ignored explicit argument %r": "no lleva ningún valor, y has puesto %r",
    "ambiguous option: %(option)s could match %(matches)s": "%(option)s puede ser %(matches)s: escríbela entera",
}


_NAMES = {"goal": "objetivo", "key": "agente", "what": "encargo", "to": "destino", "text": "texto", "id": "trabajo", "name": "nombre", "account": "cuenta",
          "kind": "tipo", "route": "cuenta/modelo", "number": "número", "target": "aplicación", "when": "cuándo", "action": "acción"}


class _Parser(argparse.ArgumentParser):
    """argparse speaks English, and answers a typo with the list of everything there is."""

    def _check_value(self, action, value):
        if action.choices is not None and value not in action.choices:
            order = isinstance(action, argparse._SubParsersAction)
            near = _nearest(value, action.choices)
            what = f"no existe la orden '{value}'" if order else f"'{value}' no vale"
            raise argparse.ArgumentError(action if action.option_strings else None, f"{what}. {near}" if near else
                                         f"{what}. Las que hay: flk --help" if order else f"{what}. Puede ser: {', '.join(action.choices)}")

    def parse_args(self, args=None, namespace=None):
        a, extra = self.parse_known_args(args, namespace)
        if extra:  # Said by the order, which is the one with the options.
            order = self.orders.get(a.command, self)
            near = _nearest(extra[0], order._option_string_actions) if extra[0].startswith("-") else "Un texto con espacios va entre comillas"
            order.error(f"sobra {' '.join(extra)}" + (f". {near}" if near else ""))
        return a

    def error(self, message):
        self.exit(2, ui.paint(f"{self.prog}: {message}", "red") + f"\nAyuda: {self.prog} --help\n")


def _nearest(text: str, known) -> str:
    near = difflib.get_close_matches(text.lower(), known, 1)
    return f"¿Querías decir {near[0]}?" if near else ""


def parser() -> argparse.ArgumentParser:
    argparse._ = lambda text: _SPANISH.get(text, text)  # Its own hook for translations, but it needs compiled catalogues.
    p = _Parser(prog="flk", description="Coordina a tus agentes de programación como un equipo.", epilog=EPILOG,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"flock {__version__}")
    sub = p.add_subparsers(dest="command", metavar="orden")
    p.orders = sub.choices

    def add(name, func, help_text, *args, **defaults):
        c = sub.add_parser(name, help=help_text, description=help_text)
        for flags, options in args:
            if flags[0] in _NAMES and "choices" not in options:
                options = {"metavar": _NAMES[flags[0]], **options}
            c.add_argument(*flags, **options)
        c.set_defaults(func=func, **defaults)
        return c

    def arg(*flags, **options):
        return flags, options

    level = arg("--level", choices=cfg.LEVELS, help="autonomía: L0 manual ... L3 autónomo")
    many = {"action": "append", "default": []}
    extra = [arg("--role", help="rol opcional"), arg("--pack", **many, help="pack que debe usar (repetible)"),
             arg("--kind", help="tipo de trabajo: frontend, backend, datos, pruebas, documentación o general"),
             arg("--advanced", action="store_true", help="trabajo difícil: usa tus modelos para lo avanzado"),
             arg("--verify", **many, help='comando que lo demuestra, p. ej. "npm test" (repetible)')]
    add("run", cmd_run, "planifica y construye un objetivo", arg("goal", nargs="?", help="qué quieres, o - para leerlo de la entrada"),
        level, arg("--budget", type=float, help="límite en USD para cuentas de API"),
        arg("--rounds", type=int, help="correcciones como máximo tras las revisiones, del 1 al 10"), arg("--plan", help="usa este plan JSON, sin gastar tokens en planificar"),
        arg("--small", action="store_true", help="es un cambio pequeño: un agente y dos vueltas como máximo"),
        arg("--full", action="store_true", help="el proceso completo, aunque parezca pequeño"),
        arg("--single", action="store_true", help="una sola tarea, sin planificar"), *extra, arg("--detach", action="store_true", help="no quedarse mirando"),
        arg("--no-gui", action="store_true", help="sin abrir la ventana de los agentes"))
    add("spawn", cmd_spawn, "añade un agente a mano", arg("key", help="nombre corto"), arg("what", help="qué debe hacer"), level, *extra,
        arg("--scope", **many, help="ruta que puede tocar (repetible)"), arg("--after", **many, help="espera a esta tarea (repetible)"),
        arg("--route", help="cuenta/modelo@esfuerzo"))
    add("status", cmd_status, "estado del trabajo", arg("--json", action="store_true"))
    add("watch", cmd_watch, "sigue el trabajo en directo y responde preguntas")
    add("view", cmd_view, "abre la ventana con un recuadro por agente, o sigue a uno aquí", arg("key", nargs="?", help="un agente, para verlo en esta terminal"),
        arg("--run", help="un trabajo anterior"), arg("--home", help=argparse.SUPPRESS))
    add("wait", cmd_wait, "espera a que haga falta alguien (para orquestadores)", arg("--timeout", default="30m"))
    add("send", cmd_send, "escribe a un agente", arg("to", help="agente, varios con comas, o all"), arg("text"),
        arg("--urgent", action="store_true", help="interrumpe su turno sin perder lo hecho"),
        arg("--type", choices=("feedback", "request", "decision", "fyi"), default="feedback"))
    add("answer", cmd_answer, "responde a una pregunta abierta", arg("words", nargs="*", metavar="[id] respuesta"), default="ok")
    add("ok", cmd_answer, "aprueba lo que está pendiente", arg("words", nargs="*", metavar="[id]"), default="ok")
    add("ack", cmd_answer, "confirma una alerta", arg("words", nargs="*", metavar="[id]"), default="visto")
    add("level", cmd_level, "cambia la autonomía del trabajo abierto", arg("level", choices=cfg.LEVELS))
    add("size", cmd_size, "corrige si el trabajo abierto es un cambio pequeño o no", arg("size", choices=("small", "full")))
    add("learn", cmd_learn, "reglas aprendidas de tus correcciones",
        arg("action", nargs="?", choices=("list", "now", "remove"), default="list", help="now: mira otra vez el último trabajo y lo que has cambiado a mano"),
        arg("number", nargs="?", type=int, help="la regla que quieres quitar"))
    add("diff", cmd_diff, "cambios del trabajo o de un agente", arg("key", nargs="?"))
    add("logs", cmd_logs, "último registro de un agente", arg("key"), arg("--checks", action="store_true", help="el de las comprobaciones"))
    add("merge", cmd_merge, "fusiona el resultado en tu rama")
    add("cancel", cmd_cancel, "cancela una tarea", arg("key"))
    add("pause", cmd_pause, "detiene el trabajo sin perder nada")
    add("resume", cmd_resume, "continúa un trabajo en pausa, o reabre el último si lo cancelaste")
    add("stop", cmd_stop, "cancela el trabajo; las ramas se conservan")
    add("queue", cmd_queue, "trabajos que esperan a que termine el abierto",
        arg("action", nargs="?", choices=("list", "first", "remove"), default="list"), arg("id", nargs="?"))
    add("clean", cmd_clean, "borra carpetas y ramas de trabajos cerrados", arg("--yes", action="store_true"),
        arg("--all", action="store_true", help="en todos los proyectos; las ramas sin fusionar se conservan"))
    add("timer", cmd_timer, "recordatorio que no gasta tokens", arg("when", help="30m, 1h... o list, cancel"), arg("text", nargs="?"),
        arg("--to", default="human"), arg("--urgent", action="store_true"))
    add("quota", cmd_quota, "cuota de cada cuenta", arg("action", nargs="?", choices=("show", "set"), default="show"), arg("account", nargs="?"),
        arg("--refresh", action="store_true"), arg("--json", action="store_true"), arg("--used", type=float, help="%% usado"),
        arg("--window", default="semana"), arg("--pool", default="default"), arg("--resets", help="p. ej. 3h, 2d"), arg("--hours", type=float),
        arg("--limit-tokens", type=int), arg("--mode", choices=("auto", "manual", "hybrid")))
    add("accounts", cmd_accounts, "cuentas y suscripciones",
        arg("action", nargs="?", choices=("list", "add", "remove", "login", "enable", "disable"), default="list"), arg("name", nargs="?"),
        arg("--tool"), arg("--api", action="store_true", help="de pago por uso: cuenta para el presupuesto en USD"))
    add("models", cmd_models, "modelos disponibles", arg("account", nargs="?"))
    add("prefer", cmd_prefer, "quién hace cada tipo de trabajo, por orden",
        arg("kind", nargs="?", help="general, frontend, backend, datos, pruebas, documentación, planificar, revisar o los tuyos"),
        arg("route", nargs="*", help="cuenta/modelo@esfuerzo, de más a menos preferido"),
        arg("--advanced", action="store_true", help="para el trabajo difícil de ese tipo"),
        arg("--only", action="store_true", default=None, help="solo estos: si no pueden, espera"),
        arg("--any", dest="only", action="store_false", default=None, help="si no pueden, sigue con los generales"),
        arg("--clear", action="store_true", help="vuelve a usar los generales"))
    add("change", cmd_change, "corrige una tarea que aún no ha empezado", arg("key"), arg("--kind"),
        arg("--difficulty", choices=("normal", "avanzado", "advanced")), arg("--route", help="cuenta/modelo@esfuerzo, solo para esta tarea"))
    add("pack", cmd_pack, "packs opcionales", arg("action", nargs="?", choices=("list", "install", "enable", "disable"), default="list"),
        arg("name", nargs="?"), arg("--variant"), arg("--project", action="store_true", help="solo en este proyecto"))
    add("profile", cmd_profile, "perfil: tipos de trabajo e instrucciones para otra clase de equipo", arg("name", nargs="?"),
        arg("--project", action="store_true", help="solo en este proyecto"))
    auto = [arg("--yes", action="store_true", help="sin preguntas, con lo que detecte"), level, arg("--permissions", choices=cfg.PERMISSIONS),
            arg("--pack", **many, help="NOMBRE=VARIANTE"), arg("--accounts", help="solo estas, con comas")]
    add("config", cmd_config, "configura cuentas, preferencias y autonomía con un menú",
        arg("section", nargs="?", choices=("cuentas", "preferencias", "autonomia", "packs", "avanzado", "probar"), help="ve directo a un apartado"), *auto)
    add("setup", cmd_config, "igual que config", *auto, section=None)
    add("init", cmd_init, "prepara la carpeta actual", arg("--hook", action="store_true", help="instala también el hook pre-commit"))
    add("doctor", cmd_doctor, "comprueba que todo funciona")
    add("dashboard", cmd_dashboard, "panel en el navegador, con todos tus proyectos", arg("--port", type=int, default=8765), arg("--no-open", action="store_true"))
    add("skill", cmd_skill, "enseña a otra aplicación a dirigir el equipo", arg("target", help="claude, codex o cursor"))
    add("bus", cmd_bus, "mensaje a otro equipo por GitHub", arg("to"), arg("text"), arg("--type", default="request"), arg("--task"),
        arg("--issue"), arg("--urgent", action="store_true"))
    add("guard", cmd_guard, "revisa los cambios preparados en Git")
    add("supervise", cmd_supervise, "(interno) supervisor")
    return p


# A worker's shell reaches this project too, but approving, merging or talking to people is not its job.
_WORKER_MAY = {"status", "quota", "models", "guard", None}


def _damaged() -> Path | None:
    """The database that SQLite cannot read. Its errors do not say which one it is."""
    root = _root()
    for file in ([paths.state_dir(root) / "flock.db"] if root else []) + [paths.user_home() / "quota.db"]:
        try:
            if file.is_file():
                with closing(sqlite3.connect(file, timeout=2)) as db:
                    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        return file
        except sqlite3.OperationalError:  # Busy, or without permission: that is another problem.
            continue
        except sqlite3.DatabaseError:
            return file
    return None


def _in_words(exc: Exception) -> str:
    """What to do about a fault of the computer rather than of Flock. Empty if it is not one that we know."""
    text = str(exc)
    if isinstance(exc, UnicodeError):
        return "Hay un texto que no está en UTF-8. Si has editado flock.toml o config.toml, guárdalo en UTF-8 y repite"
    code = getattr(exc, "errno", None)
    if code in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) or "disk is full" in text:
        return "No queda sitio en el disco. Libera espacio y repite"
    if isinstance(exc, sqlite3.Error):
        if "locked" in text:
            return "Otra orden de Flock está usando los datos de este proyecto. Espera unos segundos y repite"
        if "readonly" in text or "unable to open" in text:
            root = _root()
            return f"No puedo escribir en {f'{paths.state_dir(root)} o en ' if root else ''}{paths.user_home()}. Comprueba que son tuyas y que tienes permiso"
        if file := _damaged():
            lost = "el uso anotado" if file.name == "quota.db" else "el historial de trabajos; sus ramas flock/* siguen en Git"
            return f"{file} está dañado. Cámbiale el nombre y repite: Flock crea otro. Solo se pierde {lost}"
        return ""
    where = getattr(exc, "filename", None)
    if where and code in (errno.EACCES, errno.EPERM, errno.EROFS):
        return f"No tengo permiso para usar {where}. Comprueba que es tuyo y que se puede escribir"
    if where and code in (errno.EEXIST, errno.ENOTDIR):
        return f"No puedo usar {where}: hay un archivo donde debería haber una carpeta. Cámbiale el nombre y repite"
    if where and code == errno.EISDIR:
        return f"No puedo usar {where}: es una carpeta y debería ser un archivo. Cámbiale el nombre y repite"
    return ""


def _fault(exc: Exception, command: str) -> int:
    """One line for the person, and everything else in the file that they can send us."""
    detail, kept = traceback.format_exc(), None
    root = _root()
    for folder in ([paths.state_dir(root)] if root and paths.state_dir(root).is_dir() else []) + [paths.user_home()]:
        try:
            io.atomic_write_text(folder / "last-error.txt", detail)
            kept = folder / "last-error.txt"
            break
        except OSError:
            continue
    if not kept:
        print(detail, file=sys.stderr)
    said = _in_words(exc) or f"Error interno en flk {command}: {type(exc).__name__}: {io.clip(str(exc), 300)}. Comprueba el equipo con: flk doctor"
    print(ui.paint(f"{said}." + (f" Detalle: {kept}" if kept else ""), "red"), file=sys.stderr)
    return exit_codes.FAIL


def main(argv: list[str] | None = None) -> int:
    for fd, name in enumerate(("stdin", "stdout", "stderr")):
        if getattr(sys, name) is None:  # Whoever called closed it.
            setattr(sys, name, open(os.devnull, "w" if fd else "r", encoding="utf-8"))
    ui.setup()
    try:
        try:
            return _main(argv)
        finally:
            sys.stdout.flush()  # Not when Python exits, where nobody can catch it.
    except BrokenPipeError:  # `flk status | head -1`: they have read what they wanted.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 141
    except KeyboardInterrupt:
        return 130


def _main(argv: list[str] | None) -> int:
    p = parser()
    a = p.parse_args(argv)
    if os.environ.get("FLOCK_WORKER") and a.command not in _WORKER_MAY:
        print("Un agente del equipo no puede usar esta orden. Usa messages o question en tu respuesta final.", file=sys.stderr)
        return exit_codes.ABORTED
    if not a.command:
        p.print_help()
        return exit_codes.PASS
    try:
        if home := os.environ.get("FLOCK_HOME"):  # The supervisor and the agents read it from other folders.
            os.environ["FLOCK_HOME"] = os.path.abspath(os.path.expanduser(home))
        return a.func(a) or 0
    except BrokenPipeError:
        raise
    except UnicodeError as exc:
        return _fault(exc, a.command)
    except (ValueError, git.GitError) as exc:
        print(ui.paint(str(exc), "red"), file=sys.stderr)
        return exit_codes.FAIL
    except (KeyboardInterrupt, EOFError):  # Ctrl+C, or Ctrl+D at a question.
        print()
        return 130
    except Exception as exc:
        return _fault(exc, a.command)


if __name__ == "__main__":
    raise SystemExit(main())
