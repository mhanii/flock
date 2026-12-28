"""What the CLI and the dashboard do to a project: start work, talk to it, and look at it."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import time

from flock.budget import routing
from flock.budget.quota import Quota
from flock.common import config as cfg, git, io, paths, proc
from flock.control import direction, effort, engine, lessons, mail, plan as plans, projects, size as sizes
from flock.control.store import ACTIVE_RUN, CLOSED, Store
from flock.guards import hooks
from flock.verify import packs


class Session:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.config = cfg.load(self.root)
        self.store = Store(self.root)
        self.watch = cfg.Watch(self.config, self.root)

    @classmethod
    def here(cls, *, create: bool = False) -> "Session":
        root = git.toplevel(Path.cwd())
        if root is None:
            if not create:
                raise ValueError("Esta carpeta no es un repositorio Git. Ejecuta: flk init")
            git.run(Path.cwd(), "init", "-q", "-b", "main")
            root = Path.cwd()
        if create and git.head(root) is None:
            # Worktrees need a commit to start from. Existing files stay untouched and uncommitted.
            git.signing(root, "commit", "--allow-empty", "--no-verify", "-q", "-m", "chore: inicio del proyecto")
        hooks.exclude_runtime_files(root)
        projects.register(root)
        return cls(root)

    def close(self) -> None:
        self.store.close()

    # ---------------------------------------------------------------- starting work
    def _new_run(self, kind: str, goal: str, status: str, level: str | None, budget: float | None) -> str:
        """Open a job, or put it in the queue if there is one open: two at once on the same branch would step on each other."""
        waits = bool(self.store.active_run() or self.store.queue())
        if not self.config["accounts"]:
            raise ValueError("No hay ninguna cuenta configurada. Ejecuta: flk config")
        branch = git.out(self.root, "rev-parse", "--abbrev-ref", "HEAD")
        if branch == "HEAD":
            raise ValueError("Estás en un commit suelto. Cambia a una rama antes de empezar")
        packs.enabled(self.config, self.root)  # Fail now, not inside the supervisor.
        run_id = time.strftime("%m%d-%H%M-") + io.new_id()[:4]
        minutes = float(self.config["limits"]["max_run_m"] or 0)
        title = next((line.lstrip("# ").strip() for line in goal.splitlines() if line.strip("# ").strip()), goal)
        self.store.insert("runs", id=run_id, kind=kind, goal=goal, title=io.clip(title, 120), status="queued" if waits else status, place=time.time(),
                          level=level or self.config["autonomy"]["level"], base_branch=branch, base_sha=git.head(self.root),
                          branch=f"flock/{run_id}/main", budget_usd=budget if budget is not None else self.config["limits"]["max_budget_usd"],
                          created_at=time.time())
        self.store.meta(f"deadline:{run_id}", str(time.time() + minutes * 60 if minutes else 0))
        self.store.meta(f"first:{run_id}", status)
        self.store.meta(f"minutes:{run_id}", str(minutes))
        if budget is not None:
            self.store.meta(f"budget:{run_id}", str(budget))
        self.store.event("run", f"{'En cola' if waits else 'Nuevo trabajo'}: {title}", run_id)
        return run_id

    def uncommitted(self) -> list[str]:
        return git.changed_files(self.root, "HEAD")

    def start(self, goal: str, *, level: str | None = None, budget: float | None = None, plan: dict | None = None,
              single: dict | None = None, rounds: int | None = None, size: str | None = None) -> str:
        """Plan with a model, use the caller's plan, or run the goal as a single task."""
        if rounds is not None and not cfg.is_rounds(rounds):
            raise ValueError("Las vueltas deben ser un número del 1 al 10")
        if size not in (None, *sizes.SIZES):
            raise ValueError("El tamaño es small o full")
        if plan is None and not goal.strip():
            raise ValueError("Escribe qué quieres que se haga")
        if plan is not None:
            from flock.verify import context
            known = {p.id for p in packs.enabled(self.config, self.root)}
            plan, errors, notes = plans.check(plans.complete(plan), roles=set(context.list_roles(self.root)), packs=known,
                                              form=plans.form(self.config, self.root), most=self.config["limits"]["max_tasks"])
            if errors:
                raise ValueError("El plan no es válido:\n- " + "\n- ".join(errors))
        with self.store.tx():  # A supervisor that is still alive must see the job whole, or it looks finished.
            run_id = self._new_run("planned" if single is None else "manual", goal, "planning" if plan is None and single is None else "running",
                                   level, budget)
            if rounds is not None:
                self.store.meta(f"rounds:{run_id}", str(rounds))
            if size is not None:
                sizes.write(self.store, run_id, size=size, by="human")
            if plan is not None:
                for spec in plan["tasks"]:
                    self.store.add_task(run_id, spec)
                self.store.meta(f"plan:{run_id}", plans.render(plan, notes, self.config))
                self.store.interfaces(run_id, plan["interfaces"])
            elif single is not None:
                self.store.add_task(run_id, single)
        return run_id

    def change_task(self, key: str, **changes) -> dict:
        """Correct what kind of work a task is, or who does it, before it starts. Costs no new plan."""
        run = self.store.active_run()
        task = run and self.store.find_task(run["id"], key)
        if not task:
            raise ValueError(f"No existe '{key}' en el trabajo abierto")
        if task["status"] not in ("pending", "ready") or task["started_at"]:
            raise ValueError(f"'{key}' ya ha empezado. Escríbele con: flk send {key} \"...\"")
        changes = {k: v for k, v in changes.items() if v is not None}
        if changes.get("kind", "general") not in cfg.kinds(self.config) or changes.get("difficulty", "normal") not in cfg.DIFFICULTY:
            raise ValueError(f"Tipos: {', '.join(cfg.kinds(self.config))}. Dificultad: normal o advanced")
        if "route" in changes:
            routing.parse(changes["route"], self.config)
        with self.store.tx():
            self.store.update("tasks", task["id"], **changes)
            question = next((q for q in mail.open_questions(self.store, run["id"]) if q["kind"] == "plan"), None)
            if question:
                quota = Quota(self.config)
                try:
                    plan = {"summary": question["text"].split("\n", 1)[0], "tasks": [t for t in self.store.tasks(run["id"]) if t["status"] not in CLOSED], "questions": [], "interfaces": self.store.interfaces(run["id"])}
                    text = plans.render(plan, [], self.config, routing.Router(self.config, quota).preview)
                finally:
                    quota.close()
                self.store.update("messages", question["id"], text=text)
        return self.store.task(task["id"])

    def _status(self, run: dict) -> str:
        """What it is at, or will be when its pause ends."""
        return self.store.meta(f"paused:{run['id']}") or "running" if run["status"] == "paused" else run["status"]

    def _move(self, run: dict, status: str) -> None:
        """Change what a job is at, without ending its pause."""
        if run["status"] == "paused":
            self.store.meta(f"paused:{run['id']}", status)
        else:
            self.store.update("runs", run["id"], status=status)

    def spawn(self, spec: dict, *, level: str | None = None) -> str:
        """Add one worker by hand, to the open run or to a new one."""
        spec = {**spec, "key": plans.safe_key(spec["key"]), "title": spec.get("title") or io.clip(spec["what"], 70)}
        run = self.store.active_run()
        if run is None:
            return self.start(spec["what"], level=level, single=spec)
        if self._status(run) in ("planning", "awaiting_plan"):
            raise ValueError("Espera a que el plan esté aprobado antes de añadir agentes")
        if self.store.find_task(run["id"], spec["key"]):
            raise ValueError(f"Ya existe '{spec['key']}'. Escríbele con: flk send {spec['key']} \"...\"")
        with self.store.tx():
            self.store.add_task(run["id"], spec)
            if self._status(run) == "review":
                mail.cancel_questions(self.store, run["id"])
                self._move(run, "running")
        return run["id"]

    # ---------------------------------------------------------------- supervisor
    def ensure_supervisor(self) -> bool:
        """Start one in the background if none is alive. Returns whether it had to."""
        if self.store.supervisor_alive():
            return False
        options: dict = {"start_new_session": True}
        if proc.WINDOWS:
            # Outside the caller's job, so closing the terminal does not end the team.
            options = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | 0x01000000}
        env = {**proc.clean_env(), "PYTHONPATH": os.pathsep.join(filter(None, (
            str(Path(__file__).resolve().parents[2]), os.environ.get("PYTHONPATH"))))}
        written = paths.state_dir(self.root) / "supervisor.log"
        log = open(written, "ab")
        before = log.seek(0, os.SEEK_END)
        argv = [sys.executable, "-m", "flock", "supervise"]
        try:
            started = subprocess.Popen(argv, cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
        except PermissionError:  # The caller's job does not allow children to leave it.
            options["creationflags"] &= ~0x01000000
            started = subprocess.Popen(argv, cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **options)
        finally:
            log.close()
        deadline = time.time() + 15
        while time.time() < deadline and not self.store.supervisor_alive():
            if started.poll():  # It could not even begin. Saying that it is at work would leave the person waiting for nothing.
                said = written.read_bytes()[before:].decode("utf-8", errors="replace").strip().splitlines()
                raise ValueError(f"El supervisor no ha podido arrancar: {said[-1] if said else f'mira {written}'}\n"
                                 "El trabajo está guardado. Cuando lo arregles, sigue con: flk resume")
            time.sleep(0.1)
        return True

    def supervise(self) -> bool:
        """Be the supervisor until the work needs nobody. False if there already is one."""
        quota = Quota(self.config)
        try:
            while self.store.claim_supervisor():
                self._end_leftovers()
                eng = engine.Engine(self.root, self.config, self.store, quota)
                bus = None
                if self.config["github"]["enabled"]:
                    from flock.control import github_bus
                    bus = github_bus.start(self.store, self.root, self.config, eng.stopping)
                try:
                    eng.serve()
                except KeyboardInterrupt:
                    return True
                finally:
                    eng.stopping.set()
                    if bus:
                        bus.join(timeout=5)
                if eng.outdated:  # The rest is for a process with the new code.
                    if self._work_left():
                        proc.mark_all("")  # The new one is not ours to end.
                        self.ensure_supervisor()
                    return True
                if not self._work_left():  # Mail may have arrived just as it was closing.
                    return True
            return False
        finally:
            proc.mark_all("")
            quota.close()

    def _end_leftovers(self) -> None:
        """What the supervisor before this one had running, if it died: planners, reviews and checks, besides its agents."""
        if proc.WINDOWS:  # Its job objects have already ended it all.
            return
        mine = proc.mark_all()
        if (left := self.store.meta("mark:supervisor")) and left != mine:
            proc.kill_marked(left)
        self.store.meta("mark:supervisor", mine)

    def _work_left(self) -> bool:
        run = self.store.active_run()
        if self.store.has_timers():
            return True
        if self.learning():
            return True
        if not run:
            return bool(self.store.queue())
        if run["status"] == "paused":
            return False
        if self.store.one("SELECT 1 x FROM messages WHERE run_id=? AND type='question' AND answer!='' AND kind NOT LIKE '%/handled'", run["id"]):
            return True
        return run["status"] != "review" or any(
            mail.pending(self.store, run["id"], t["key"], waking_only=True) for t in self.store.tasks(run["id"]))

    def learning(self) -> bool:
        """Whether a closed job is still to be looked at for what the person corrected in it."""
        return self.config["context"]["learn"] and lessons.due(self.store) is not None

    def learn_now(self) -> None:
        """Look again at the last closed job, with what the person has changed by hand since then."""
        if not lessons.ask_now(self.store):
            raise ValueError("No veo ninguna corrección en el último trabajo, ni cambios tuyos en sus archivos")
        self.ensure_supervisor()

    # ---------------------------------------------------------------- talking
    def send(self, to: str, text: str, *, urgent: bool = False, sender: str = "human", type: str = "feedback") -> list[str]:
        run = self.store.last_run()
        if not run or run["status"] not in ACTIVE_RUN:
            raise ValueError("No hay ningún trabajo abierto")
        names = {t["key"] for t in self.store.tasks(run["id"])}
        wanted = [n.strip().lstrip("@").lower() for n in to.split(",")]
        if missing := [n for n in wanted if n not in names | {"all", "todos", "human"}]:
            raise ValueError(f"No existe '{missing[0]}'. Agentes: {', '.join(sorted(names)) or 'ninguno'}")
        return mail.send(self.store, run_id=run["id"], sender=sender, to=to, type=type, text=text, urgent=urgent)

    def answer(self, text: str, message_id: str | None = None) -> dict:
        questions = mail.open_questions(self.store)
        if message_id is None:
            # A proposed rule can wait: it must not get in the way of what the open job asks.
            asked = [q for q in questions if q["kind"] != lessons.KIND]
            if not asked:
                if direction.hear(self.store, self.store.active_run(), text):
                    return {"sender": "flock", "answer": "lo tendrá en cuenta ahora mismo"}
                if not questions:
                    raise ValueError("No hay nada pendiente de respuesta")
            questions = asked or questions
            if len(questions) > 1:
                listed = "\n".join(f"  {q['id']}  {io.clip(q['text'], 80)}" for q in questions)
                raise ValueError(f"Hay varias preguntas abiertas. Indica cuál:\n{listed}")
            message_id = questions[0]["id"]
        question = next((q for q in questions if q["id"] in (message_id, f"m-{message_id}")), None)
        if question and text.strip().isdigit():  # An option that carries its own number is called by it, wherever it is on the list.
            own = next((o for o in question["options"] if o.startswith(f"{int(text)}. ")), None)
            numbered = any(re.match(r"\d+\. ", o) for o in question["options"])
            text = own or (question["options"][int(text) - 1] if not numbered and 1 <= int(text) <= len(question["options"]) else text)
        with self.store.tx():
            done = mail.close(self.store, message_id, text)
            if done["kind"] == lessons.KIND:
                lessons.answered(self.store, done, text)
        return done

    def set_level(self, level: str) -> None:
        run = self.store.active_run()
        if not run:
            raise ValueError("No hay ningún trabajo abierto. El nivel por defecto se cambia con: flk config")
        self.store.update("runs", run["id"], level=level)
        self.store.event("level", f"Nivel de autonomía: {level}", run["id"])
        if level in ("L2", "L3"):  # What only the old level needed approval for goes on by itself.
            for q in mail.open_questions(self.store, run["id"]):
                if q["kind"] in ("plan", "delivery", "direction"):
                    mail.close(self.store, q["id"], "ok")

    def set_size(self, size: str) -> str:
        """The person knows better than Flock how big their request is. Nothing that is done is lost."""
        run = self.store.active_run()
        if not run:
            raise ValueError("No hay ningún trabajo abierto. Al empezar uno: flk run --small, o --full")
        if size not in sizes.SIZES:
            raise ValueError("El tamaño es small o full")
        before = sizes.read(self.store, run["id"]).get("size")
        sizes.write(self.store, run["id"], size=size, by="human")
        words = "cambio pequeño" if size == "small" else "proceso completo"
        self.store.event("size", f"Has elegido: {words}", run["id"])
        if before == size:
            return f"Ya iba como {words}."
        if direction.again(self.store, run):
            return f"Sigue como {words}, sobre lo que ya está hecho."
        effort.mixed(self.store, run["id"])
        if size == "full" and before == "small":
            task = self.store.find_task(run["id"], "cambio")
            if task and self._status(run) == "review":  # It was finished: what is missing is that everybody looks at it.
                mail.cancel_questions(self.store, run["id"])
                self.store.meta(f"looks:{task['id']}", '{"looks": 0, "ts": 0, "versions": []}')
                self.store.update("tasks", task["id"], status="to_check")
                self._move(run, "running")
                return "Se revisa entero, como los trabajos grandes."
            if task and not task["summary"]:
                mail.cancel_questions(self.store, run["id"])  # Its task is about to go away.
                told = self.store.all("SELECT text FROM messages WHERE run_id=? AND recipient=? AND sender='human' ORDER BY created_at", run["id"], task["key"])
                if told:  # Who plans must know it too.
                    self.store.meta(f"notes:{run['id']}", "\n".join(m["text"] for m in told))
                self._move(run, "planning")
                return "Se planifica desde el principio, con el proceso completo."
        return f"Desde ahora va como {words}."

    def stop(self) -> dict:
        run = self.store.active_run()
        if not run:
            raise ValueError("No hay ningún trabajo abierto")
        engine.close_run(self.store, run, "cancelled", "Cancelado por el usuario")
        self._go_on()
        return run

    def pause(self) -> dict:
        """Stop spending without losing anything: agents end their turn now and continue in the same conversation later."""
        run = self.store.active_run()
        if not run:
            raise ValueError("No hay ningún trabajo abierto")
        if run["status"] == "paused":
            raise ValueError("El trabajo ya está en pausa")
        with self.store.tx():
            now = self.store.run(run["id"])["status"]  # It may have moved on since.
            if now not in ACTIVE_RUN or now == "paused":
                raise ValueError("El trabajo acaba de cambiar. Mira cómo está con: flk status")
            self.store.meta(f"paused:{run['id']}", now)
            self.store.update("runs", run["id"], status="paused")
        self.store.event("run", "En pausa", run["id"])
        return run

    def resume(self) -> str:
        """Continue a paused job, wake up its supervisor, or reopen the last one if it was cancelled."""
        run, text = self.store.active_run(), ""
        if run is None and (last := self.store.last_run()) and last["status"] == "cancelled":
            engine.reopen_run(self.store, self.root, last)
            text = "Reabierto donde estaba."
        elif run is None and not self.store.queue():
            raise ValueError("No hay ningún trabajo que continuar")
        elif run and run["status"] == "paused":
            self.store.update("runs", run["id"], status=self.store.meta(f"paused:{run['id']}") or "running")
            self.store.event("run", "Continúa", run["id"])
            text = "Continúa donde estaba."
        started = self.ensure_supervisor()
        return text or ("Supervisor en marcha." if started else "El supervisor ya estaba en marcha.")

    def _go_on(self) -> None:
        if self.store.queue() or self.learning():
            self.ensure_supervisor()

    def queued(self, run_id: str, action: str) -> None:
        """Move a waiting job to the front, or take it out."""
        waiting = self.store.queue()
        run = next((r for r in waiting if r["id"] == run_id), None)
        if not run:
            raise ValueError(f"'{run_id}' no está en la cola")
        if action == "first":
            self.store.update("runs", run_id, place=(waiting[0]["place"] or 0) - 1)
        else:
            self.store.update("runs", run_id, status="cancelled", summary=Store.UNQUEUED, finished_at=time.time())

    def cancel_task(self, key: str) -> None:
        run = self.store.active_run()
        task = run and self.store.find_task(run["id"], key)
        if not task:
            raise ValueError(f"No existe '{key}' en el trabajo abierto")
        with self.store.tx():
            if self.store.task(task["id"])["status"] in CLOSED:
                raise ValueError(f"'{key}' ya ha terminado")
            self.store.update("tasks", task["id"], status="cancelled", reason="Cancelada por el usuario")
            mail.cancel_questions(self.store, run["id"], task["id"])
        self.store.event("cancel", f"{key} cancelada", run["id"], task["id"])

    def merge(self) -> str:
        run = self.store.active_run()
        if not run or run["status"] != "review":
            raise ValueError("No hay ningún trabajo listo para fusionar")
        sha = engine.merge_run(self.store, self.root, run)
        self._go_on()
        return sha

    # ---------------------------------------------------------------- looking
    def snapshot(self, run_id: str | None = None, events: int = 40) -> dict:
        """Everything the dashboard and 'flk status --json' show."""
        run = self.store.run(run_id) if run_id else self.store.last_run()
        base = {"project": self.root.name, "path": str(self.root), "supervisor": self.store.supervisor_alive(),
                "now": time.time(), "run": None, "tasks": [], "questions": mail.open_questions(self.store), "timers": [],
                "events": [], "gates": {}, "spent": None,
                "queue": [{k: r[k] for k in ("id", "title", "goal", "created_at")} for r in self.store.queue()]}
        if not run:
            return base
        tasks = self.store.tasks(run["id"])
        usage = {r["task_id"]: r for r in self.store.all(
            "SELECT task_id, COUNT(*) turns, SUM(input) input, SUM(cached) cached, SUM(output) output FROM turns "
            "WHERE run_id=? GROUP BY task_id", run["id"])}
        checks: dict[str, dict] = {}
        for g in self.store.all("SELECT task_id, gate, verdict, result FROM gates WHERE run_id=? ORDER BY id", run["id"]):
            checks.setdefault(g["task_id"] or "run", {})[g["gate"]] = {
                "verdict": g["verdict"], "summary": io.clip(g["result"].get("summary"), 400),
                "issues": len(g["result"].get("issues") or [])}
        keep = ("id", "key", "title", "what", "kind", "difficulty", "role", "packs", "scope", "depends_on", "verify", "status", "reason", "attempt",
                "escalated", "summary", "account", "model", "step", "step_at", "started_at", "branch", "wake_at")
        return {**base, "run": {**run, "size": sizes.read(self.store, run["id"]).get("size")}, "spent": self.store.spent(run["id"]),
                "tasks": [{**{k: t[k] for k in keep}, "usage": usage.get(t["id"]), "gates": checks.get(t["id"], {})} for t in tasks],
                "gates": checks.get("run", {}),
                "timers": self.store.all("SELECT * FROM timers ORDER BY due_at"),
                "events": self.store.all("SELECT * FROM (SELECT * FROM events WHERE run_id=? OR run_id IS NULL ORDER BY id DESC "
                                         "LIMIT ?) ORDER BY id", run["id"], events)}
