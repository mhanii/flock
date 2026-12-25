"""The supervisor. It decides everything that does not need a model: order, retries, checks, merges.

Task states:
  pending -> ready -> running -> to_check -> checking -> approved -> integrating -> done
  waiting_mail (another worker's answer), waiting_human (a person's), failed, cancelled
Every state lives in SQLite, so the supervisor can die at any point and continue later.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
import hashlib
import json
from pathlib import Path
import re
import threading
import time
import traceback

from flock.adapters import invoke, registry
from flock.budget import pricing, probes
from flock.budget.quota import Quota
from flock.budget.routing import Choice, Route, Router
from flock.common import gate, git, io, paths, proc, schema
from flock.control import mail, plan as plans, worktrees
from flock.control.store import CLOSED, Store
from flock.verify import commands, compact, context, gates, packs as packs_mod, repo_map, review, scope

TICK = 0.25
SMALL_DIFF = 20       # Changed lines. The final review skips anything smaller.
YES = {"ok", "si", "sí", "yes", "y", "s", "aprobar", "aprobado", "approve", "fusionar", "merge", "continuar", "ampliar",
       "reintentar", "retry", "visto"}
NO = {"no", "n", "cancelar", "parar", "stop", "cancel"}


def intent(answer: str) -> str:
    """'yes', 'no', 'skip' or 'notes' (free text that a worker or the planner should read)."""
    word = answer.strip().lower().rstrip(".!")
    return "yes" if word in YES else "no" if word in NO else "skip" if word in ("saltar", "skip") else "notes"


@dataclass
class Job:
    thread: threading.Thread
    stop: threading.Event = field(default_factory=threading.Event)
    why: str = ""


class Engine:
    def __init__(self, root: Path, config: dict, store: Store, quota: Quota):
        self.root, self.config, self.store, self.quota = Path(root), config, store, quota
        self.router = Router(config, quota)
        self.packs = packs_mod.enabled(config, self.root)
        self.jobs: dict[str, Job] = {}
        self.busy: Counter[str] = Counter()
        self.broken: dict[str, str] = {}   # Accounts that cannot run: not logged in or not installed.
        self.refused: set[tuple[str, str]] = set()  # (account, model) that its CLI says it does not have.
        self.pick_lock, self.merge_lock = threading.Lock(), threading.Lock()
        self.env = ""
        self.stopping = threading.Event()
        self._refreshed = 0.0

    # ================================================================ main loop
    def serve(self) -> None:
        """Run until there is nothing left to do. The caller must own the supervisor claim."""
        self.recover()
        beat = 0.0
        try:
            while not self.stopping.is_set():
                if time.time() - beat > 3:
                    beat = time.time()
                    self.store.meta("beat", str(beat))
                    self._refresh_quota()
                if not self.tick():
                    break
                self.stopping.wait(TICK)
        finally:
            for job in self.jobs.values():
                job.why = job.why or "shutdown"
                job.stop.set()
            for job in list(self.jobs.values()):
                job.thread.join(timeout=20)
            self.store.release_supervisor()

    def tick(self) -> bool:
        """One pass. Returns False when the supervisor can exit."""
        self.jobs = {k: j for k, j in self.jobs.items() if j.thread.is_alive()}
        mail.fire_due(self.store)
        self._apply_answers()
        run = self.store.active_run()
        if run is None:
            self._stop_jobs(lambda key: True, "cancel")
            return bool(self.jobs)
        if run["status"] == "planning" and f"plan:{run['id']}" not in self.jobs:
            self._spawn(f"plan:{run['id']}", self._plan, run["id"])
        elif run["status"] in ("running", "review"):
            self._schedule(run)
            run = self.store.run(run["id"])
        # In review nothing happens until a person answers, and their command starts a supervisor again.
        return run["status"] != "review" or bool(self.jobs) or bool(self.store.one("SELECT 1 x FROM timers"))

    def _spawn(self, name: str, target, *args) -> Job:
        stop = threading.Event()
        job = Job(threading.Thread(target=self._guarded, args=(name, target, args), daemon=True, name=name), stop)
        self.jobs[name] = job
        job.thread.start()
        return job

    def _guarded(self, name: str, target, args) -> None:
        try:
            target(*args)
        except Exception as exc:  # A bug or a full disk must reach the person, not vanish with the thread.
            io.atomic_write_text(paths.state_dir(self.root) / "last-error.txt", traceback.format_exc())
            kind, _, ident = name.partition(":")
            text = f"Error interno en {name}: {type(exc).__name__}: {io.clip(str(exc), 300)}"
            if kind == "task" and (task := self.store.task(ident)):
                self._pause(task, "stalled", text, ["reintentar", "saltar", "parar"])
            elif kind == "direction":  # It is an extra: the work goes on without it.
                self.store.event("direction", text, ident)
                self._direction(ident, {"status": "none"})
            else:
                run_id = ident
                self.store.update("runs", run_id, status="failed", finished_at=time.time(), summary=text)
                mail.alert(self.store, run_id=run_id, text=text)

    def _stop_jobs(self, which, why: str) -> None:
        for key, job in self.jobs.items():
            if which(key) and not job.stop.is_set():
                job.why = why
                job.stop.set()

    def _refresh_quota(self) -> None:
        every = float(self.config["quota"]["refresh_s"])
        if "quota" in self.jobs or time.time() - self._refreshed < every:
            return
        self._refreshed = time.time()
        self._spawn("quota", self._quota_job, every)

    def _quota_job(self, every: float) -> None:
        probes.refresh(self.quota, max_age_s=every * 0.8)
        warn = float(self.config["quota"]["warn_pct"])
        for entry in self.quota.snapshot():
            for w in entry["windows"]:
                key = f"warned:{entry['account']}:{w['pool']}:{w['window']}"
                if w["used_pct"] >= warn and self.store.meta(key) != str(w["resets_at"]):
                    self.store.meta(key, str(w["resets_at"]))
                    self.store.event("quota", f"{entry['account']} ({w['pool']}) al {w['used_pct']:.0f}% de su límite de "
                                              f"{w['window']}. Las tareas nuevas usarán otra cuenta si la hay.")

    def recover(self) -> None:
        """Pick up where a previous supervisor left off."""
        run = self.store.active_run()
        if not run:
            return
        if run["worktree"] and Path(run["worktree"]).is_dir() and run["status"] in ("running", "review"):
            git.run(Path(run["worktree"]), "merge", "--abort", check=False)
            if good := self.store.meta(f"good:{run['id']}"):
                git.run(Path(run["worktree"]), "reset", "--hard", "-q", good)
        for t in self.store.tasks(run["id"]):
            if t["pid"] and not proc.WINDOWS and t["status"] == "running" and proc.alive(t["pid"]):
                proc.kill_group(t["pid"])  # On Windows the job object already ended it.
            if t["status"] == "running":
                if not t["session_id"]:
                    self.store.execute("UPDATE messages SET delivered_at=NULL WHERE run_id=? AND recipient=? AND delivered_at>=?",
                                       run["id"], t["key"], t["started_at"] or 0)
                self.store.update("tasks", t["id"], status="ready", pid=None, note=(
                    "Your previous turn was cut off by a restart, not by a problem with the task. Check `git status` and `git diff` "
                    "for your partial work, continue from there and finish the whole task."))
            elif t["status"] == "checking":
                self.store.update("tasks", t["id"], status="to_check")
            elif t["status"] == "integrating":
                self.store.update("tasks", t["id"], status="approved")

    # ================================================================ answers from people
    def _apply_answers(self) -> None:
        for q in self.store.all("SELECT * FROM messages WHERE type IN ('question','blocker') AND closed_at IS NOT NULL "
                                "AND kind NOT LIKE '%/handled'"):
            self.store.update("messages", q["id"], kind=q["kind"] + "/handled")
            run = self.store.run(q["run_id"]) if q["run_id"] else None
            if not run or not q["answer"]:
                continue
            handler = {"plan": self._answer_plan, "merge": self._answer_merge, "budget": self._answer_budget,
                       "direction": self._answer_direction}.get(q["kind"])
            if handler:
                handler(run, q["answer"])
            elif q["task_id"] and (task := self.store.task(q["task_id"])):
                self._answer_task(run, task, q["kind"], q["answer"])

    def _answer_plan(self, run: dict, answer: str) -> None:
        if run["status"] != "awaiting_plan":
            return
        what = intent(answer)
        if what == "yes":
            self.store.update("runs", run["id"], status="running")
        elif what == "no":
            self._close_run(run, "cancelled", "Cancelado antes de empezar")
        else:
            self.store.meta(f"notes:{run['id']}", answer)
            self.store.update("runs", run["id"], status="planning")

    def _answer_direction(self, run: dict, answer: str) -> None:
        """A number or a name chooses. Anything else goes back to the director as notes."""
        state = self._direction(run["id"])
        if state.get("status") != "asking":
            return
        said, options = answer.strip().lower().rstrip("."), [str(o).lower() for o in state["options"]]
        choice, note = next((n for n, o in enumerate(options, 1) if said in (str(n), o, o.partition(". ")[2])), 0), ""
        if not choice and (more := re.match(r"\s*(\d)\s*[,.:;)-]?\s+(\S.*)", answer, re.S)) and 1 <= int(more[1]) <= len(options):
            choice, note = int(more[1]), more[2].strip()  # "2, with this change": chosen, and the pack reads the rest.
        if not choice and intent(answer) == "yes":
            choice = state["recommended"]
        if choice:
            self._direction(run["id"], {**state, "status": "chosen", "choice": choice, "note": note})
            return
        notes = "None of the three. Propose three that are clearly different from these." if intent(answer) in ("no", "skip") else answer
        self._direction(run["id"], {"status": "todo", "pack": state["pack"], "answer": state["answer"], "notes": notes})

    def _answer_merge(self, run: dict, answer: str) -> None:
        if run["status"] != "review" or intent(answer) in ("no", "skip"):
            return
        if intent(answer) == "yes":
            try:
                merge_run(self.store, self.root, run)
            except (git.GitError, ValueError) as exc:
                self._ask_merge(run, f"No se pudo fusionar: {exc}")
            return
        self._fix(run, "ajustes", io.clip(answer, 60), answer, sender="human")

    def _owner(self, done: list[dict], file: str | None) -> dict | None:
        """The finished task that a file belongs to, if there is only one candidate."""
        if len(done) > 1:
            done = [t for t in done if file and t["scope"] and scope.allowed(file, t["scope"])]
        return done[0] if len(done) == 1 and done[0]["session_id"] else None

    def _fix(self, run: dict, key: str, title: str, what: str, *, sender: str, issues: list[dict] = ()) -> None:
        """Send corrections to whoever did the work: its session already knows the code, and the person chose
        that model for that kind of work. What belongs to nobody in particular becomes one new task."""
        tasks = self.store.tasks(run["id"])
        done = [t for t in tasks if t["status"] == "done"]
        named = re.match(r"@?([a-z0-9-]+):\s+(.+)", what, re.S)
        if named and (one := next((t for t in done if t["key"] == named[1]), None)):  # "web: más contraste"
            letters = {one["key"]: named[2]}
        else:
            owners = [self._owner(done, i["file"]) for i in issues] or [self._owner(done, None)]
            letters = {} if None in owners else {
                o["key"]: what + "".join("\n" + gate.issue_line(i) for i, who in zip(issues, owners) if who is o or who["key"] == o["key"])
                for o in owners}
        for name, text in letters.items():
            mail.send(self.store, run_id=run["id"], sender=sender, to=name, type="feedback", text=text)
        if not letters:
            used = {t["key"] for t in tasks}
            key = next(k for k in (f"{key}-{n}" if n > 1 else key for n in range(1, 100)) if k not in used)
            kinds = {t["kind"] for t in done}
            task_id = self.store.add_task(run["id"], {
                "key": key, "title": title, "what": what + "".join("\n" + gate.issue_line(i) for i in issues),
                "kind": kinds.pop() if len(kinds) == 1 else "general",
                "difficulty": "advanced" if any(t["difficulty"] == "advanced" for t in done) else "normal",
                "verify": _dedupe(c for t in done for c in t["verify"]), "packs": sorted({p for t in done for p in t["packs"]}),
                "preview": next((t["preview"] for t in reversed(done) if t["preview"]), None)})
            self.store.meta(f"optional:{task_id}", "1")
        self.store.update("runs", run["id"], status="running")

    def _answer_budget(self, run: dict, answer: str) -> None:
        if intent(answer) != "yes":
            self._close_run(run, "cancelled", "Detenido al agotar el presupuesto")
            return
        extra = float(self.config["limits"]["max_budget_usd"] or 0)
        self.store.update("runs", run["id"], budget_usd=(run["budget_usd"] or 0) + extra, warned=0)
        self.store.meta(f"deadline:{run['id']}", str(self._deadline_from_now()))

    def _answer_task(self, run: dict, task: dict, kind: str, answer: str) -> None:
        if task["status"] != "waiting_human":
            return
        what = intent(answer)
        if kind == "delivery" and what == "yes":
            self._set(task, status="approved", reason="")
        elif kind == "worker":
            mail.send(self.store, run_id=run["id"], sender="human", to=task["key"], type="answer", text=answer, task_id=task["id"],
                      quiet=True)
            self._set(task, status="ready", reason="")
        elif what == "no" and kind != "alert":
            self._close_run(run, "cancelled", f"Detenido por el usuario en {task['key']}")
        elif what == "skip":
            self._set(task, status="failed", reason="Saltada por el usuario")
        else:
            if what == "notes":
                mail.send(self.store, run_id=run["id"], sender="human", to=task["key"], type="feedback", text=answer,
                          task_id=task["id"], quiet=True)
            self._set(task, status="ready", reason="", attempt=0, same_errors=0, fingerprint="", wake_at=0)

    # ================================================================ scheduling
    def _schedule(self, run: dict) -> None:
        tasks = self.store.tasks(run["id"])
        by_key = {t["key"]: t for t in tasks}
        for t in tasks:
            name, status = f"task:{t['id']}", t["status"]
            if name in self.jobs:
                if status == "cancelled":
                    self._stop_jobs(lambda k, n=name: k == n, "cancel")
                elif status == "running" and any(m["urgent"] for m in mail.pending(self.store, run["id"], t["key"], waking_only=True)):
                    self._stop_jobs(lambda k, n=name: k == n, "urgent")
                continue
            if status == "pending":
                if all(d in by_key and by_key[d]["status"] == "done" for d in t["depends_on"]):
                    self._set(t, status="ready")
            elif status in ("waiting_mail", "waiting_human", "done") and (
                    waiting := mail.pending(self.store, run["id"], t["key"], waking_only=True)):
                if status == "waiting_human" and not any(m["sender"] in ("human", "timer") for m in waiting):
                    continue  # Its open question is for a person; mail from others can wait for that turn.
                mail.cancel_questions(self.store, run["id"], t["id"])
                self._set(t, status="ready", attempt=0, same_errors=0, wake_at=0)
        if run["status"] == "review":
            if any(t["status"] not in CLOSED for t in self.store.tasks(run["id"])):
                mail.cancel_questions(self.store, run["id"])
                self.store.update("runs", run["id"], status="running")
            return
        spend = not self._over_budget(run)
        self._launch(run, spend)
        if spend:
            self._settle(run)

    def _launch(self, run: dict, spend: bool) -> None:
        """Start whatever can start. Checks and merges are free, so they continue without budget."""
        now, frozen = time.time(), bool(mail.alerts(self.store))
        limit = int(self.config["limits"]["max_parallel"])
        for t in self.store.tasks(run["id"]):
            if sum(k.startswith("task:") for k in self.jobs) >= limit:
                return
            name = f"task:{t['id']}"
            if name in self.jobs:
                continue
            if t["status"] == "to_check":
                self._spawn(name, self._check, t["id"])
            elif t["status"] == "approved":
                self._spawn(name, self._integrate, t["id"])
            elif t["status"] == "pending" and spend and not frozen:
                self._needs_direction(run, t)  # Ask at the start, while other tasks work, and not halfway.
            elif t["status"] == "ready" and t["wake_at"] <= now and spend:
                if frozen and not t["worktree"]:
                    continue  # An unacknowledged alert stops new workers, not those already at it.
                if self._needs_direction(run, t):
                    continue  # Only the tasks of that pack wait. The rest go on.
                last = self.store.one("SELECT escalated FROM turns WHERE task_id=? AND kind='worker' ORDER BY id DESC LIMIT 1", t["id"])
                choice = self._reserve(t["kind"], t["difficulty"], escalated=bool(t["escalated"]), override=t["route"],
                                       session=(t["session_account"], bool(last and last["escalated"])) if t["session_id"] else None)
                if choice.route:
                    self._set(t, status="running", started_at=now, reason="", account=choice.route.account,
                              model=choice.route.model, step="", step_at=now)
                    self._spawn(name, self._work, t["id"], choice.route, choice.reason)
                elif choice.wake_at:
                    if choice.wake_at - now > 60 and t["reason"] != choice.reason:
                        self.store.event("quota", f"{t['key']} espera cuota hasta {time.strftime('%d/%m %H:%M', time.localtime(choice.wake_at))}: "
                                                  f"{choice.reason}", run["id"], t["id"])
                    self._set(t, wake_at=min(choice.wake_at, now + 300), reason=choice.reason)
                else:
                    self._pause(t, "stalled", f"No hay ninguna cuenta que pueda trabajar: {choice.reason}",
                                ["reintentar", "parar"])
                    self.broken.clear()
                    self.refused.clear()

    def _settle(self, run: dict) -> None:
        """Nothing is moving: finish the run, or break a deadlock between workers waiting for each other."""
        if any(k.startswith(("task:", "final:")) for k in self.jobs):
            return
        tasks = self.store.tasks(run["id"])
        if any(t["status"] in ("ready", "to_check", "approved", "waiting_human") for t in tasks):
            return
        waiting = [t for t in tasks if t["status"] == "waiting_mail"]
        if waiting:
            mail.send(self.store, run_id=run["id"], sender="flock", to=waiting[0]["key"], type="decision",
                      text="Nobody can answer you now. Decide for yourself, state your assumption in summary, and finish.")
            return
        if any(t["status"] == "pending" and all(d["status"] == "done" for d in tasks if d["key"] in t["depends_on"]) for t in tasks):
            return  # Becomes ready on the next pass.
        for t in tasks:
            if t["status"] == "pending":
                self._set(t, status="cancelled", reason="Depende de una tarea que no terminó")
        self._spawn(f"final:{run['id']}", self._finish, run["id"])

    def _deadline_from_now(self) -> float:
        minutes = float(self.config["limits"]["max_run_m"] or 0)
        return time.time() + minutes * 60 if minutes else 0

    def _over_budget(self, run: dict) -> bool:
        limit, usd = run["budget_usd"] or 0, self.store.spent(run["id"])["usd"]
        deadline = float(self.store.meta(f"deadline:{run['id']}") or 0)
        reason = ""
        if limit and usd >= limit:
            reason = f"Presupuesto agotado: {usd:.2f} de {limit:.2f} USD"
        elif deadline and time.time() > deadline:
            reason = "Se acabó el tiempo previsto para este trabajo"
        elif limit and usd >= limit * 0.7 and not run["warned"]:
            self.store.update("runs", run["id"], warned=1)
            self.store.event("budget", f"Gastado el 70% del presupuesto: {usd:.2f} de {limit:.2f} USD", run["id"])
        if reason and not any(q["kind"] == "budget" for q in mail.open_questions(self.store, run["id"])):
            mail.ask_human(self.store, run_id=run["id"], kind="budget", text=f"{reason}. ¿Ampliar y seguir?",
                           options=["ampliar", "parar"])
        return bool(reason)

    # ================================================================ accounts
    def _reserve(self, kind: str, difficulty: str = "normal", **options) -> Choice:
        with self.pick_lock:
            choice = self.router.pick(kind, difficulty, busy=self.busy, skip=set(self.broken), refused=set(self.refused), **options)
            if choice.route:
                self.busy[choice.route.account] += 1
            return choice

    def _release(self, route: Route) -> None:
        with self.pick_lock:
            self.busy[route.account] -= 1

    def _invoke(self, run_id: str, task_id: str | None, kind: str, route: Route, turn: invoke.Turn, *,
                escalated: bool = False, **hooks) -> invoke.TurnResult:
        """One model turn, with its telemetry and the consequences for the account."""
        account = self.config["accounts"][route.account]
        result = invoke.invoke(route.tool, turn, command=account.get("command"), env=account.get("env"), **hooks)
        usage, billing = result.usage, account.get("billing", "subscription")
        usd = pricing.estimate(route.model, usage, self.config["pricing"])
        self.store.insert("turns", ts=time.time(), run_id=run_id, task_id=task_id, kind=kind, account=route.account,
                          tool=route.tool, model=route.model, effort=route.effort, billing=billing, input=usage.input_tokens,
                          cached=usage.cached_tokens, output=usage.output_tokens, usd=usd, duration_s=result.duration_s,
                          outcome=result.error_kind, escalated=int(escalated))
        self.quota.record_usage(route.account, route.pool, route.model, self.root.name, usage.input_tokens,
                                usage.cached_tokens, usage.output_tokens, usd)
        if result.error_kind == "quota":
            until = self.quota.trip(route.account, route.pool, result.error, result.retry_after_s)
            self.store.event("quota", f"{route.account} ha llegado a su límite. Vuelve a las "
                                      f"{time.strftime('%H:%M', time.localtime(until))}", run_id, task_id)
        elif result.error_kind in ("auth", "cli_missing"):
            self.broken[route.account] = result.error
            self.store.event("account", f"{route.account} no puede trabajar ({io.clip(result.error, 160)}). "
                                        f"Revisa con: flk accounts login {route.account}", run_id, task_id)
        elif result.wrong_model:
            self.refused.add((route.account, route.model))
            self.store.event("account", f"{route.account} no ofrece el modelo {route.model}, así que se salta en este trabajo. "
                                        f"Los que tiene: flk models {route.account}", run_id, task_id)
        elif result.ok:
            self.quota.reset_breaker(route.account, route.pool)
        return result

    def _ask_model(self, run_id: str, task_id: str | None, kind: str, make_turn, *, avoid_tool: str | None = None,
                   work: tuple[str, str] | None = None, insist: str = "",
                   stop: threading.Event | None = None) -> tuple[invoke.TurnResult | None, str]:
        """Planner, directors and reviewers: try accounts in order until one answers. Returns (result, problem).
        work borrows the person's preferences for a kind of task and its difficulty.
        insist is what to say, once and in the same conversation, to a model that ends without a valid answer."""
        problem, tries, hiccup = "", 0, False
        patience = time.time() + (3600 if kind == "prototype" else 12)
        while tries < 6:
            choice = self._reserve(*(work or (kind,)), avoid_tool=avoid_tool)
            if not choice.route:
                if choice.wake_at and choice.wake_at - time.time() < 5 and time.time() < patience:  # Only busy: a slot opens soon.
                    if (stop or self.stopping).wait(2):
                        return None, "detenido"
                    continue
                return None, choice.reason or problem
            tries += 1
            try:
                turn = make_turn(choice.route)
                result = self._invoke(run_id, task_id, kind, choice.route, turn, stop=stop)
                if insist and result.ok and result.session_id and registry.get(choice.route.tool)["capabilities"]["resume"] \
                        and schema.check(result.data or {}, turn.schema):
                    self.store.event("nudge", f"{choice.route.account} terminó sin una respuesta válida. Se le pide otra vez, "
                                              "en la misma conversación", run_id, task_id)
                    again = replace(turn, prompt=insist, session_id=result.session_id, images=[])
                    result = self._invoke(run_id, task_id, kind, choice.route, again, stop=stop)
            finally:
                self._release(choice.route)
            if result.ok or result.error_kind == "interrupted":
                return result, ""
            problem = f"{choice.route.account}: {io.clip(result.error, 200)}"
            if result.error_kind not in ("quota", "auth", "cli_missing") and not result.wrong_model:
                if hiccup or result.error_kind != "unknown" or result.usage.output_tokens:
                    return None, problem
                hiccup = True  # The service failed before the model said a word. Once is not a reason to give up a whole job.
                self.store.event("retry", f"{problem}. Se intenta otra vez", run_id, task_id)
        return None, problem

    # ================================================================ planning
    def _logs(self, run_id: str, name: str) -> Path:
        folder = paths.state_dir(self.root) / "runs" / run_id / name
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _environment(self) -> str:
        self.env = self.env or context.environment(self.root)
        return self.env

    def _integration(self, run: dict) -> Path:
        if run["worktree"] and Path(run["worktree"]).is_dir():
            return Path(run["worktree"])
        path = worktrees.create(self.root, f"{run['id']}-main", run["branch"], run["base_sha"])
        self.store.update("runs", run["id"], worktree=str(path))
        self.store.meta(f"good:{run['id']}", git.head(path))
        return path

    def _plan(self, run_id: str) -> None:
        run = self.store.run(run_id)
        stop = self.jobs[f"plan:{run_id}"].stop
        tree = self._integration(run)
        roles = {k: v for k, v in context.list_roles(self.root).items() if k in self.config["roles"]}
        notes = self.store.meta(f"notes:{run_id}") or ""
        extra = ""
        if notes:
            old = self.store.meta(f"plan:{run_id}") or ""
            extra = f"Your previous plan:\n{old}\n\nThe human asked for these changes:\n{notes}"
        prompt = context.planner(
            run["goal"], repo_map=repo_map.build(tree, max_chars=int(self.config["context"]["repo_map_chars"])),
            env=self._environment(), roles=roles, packs=self.packs, always=self.config["verify"]["commands"], notes=extra)
        self.store.event("plan", "Preparando el plan", run_id)
        for attempt in range(2):
            result, problem = self._ask_model(run_id, None, "plan", lambda r: invoke.Turn(
                prompt, tree, model=r.model, effort=r.effort, schema="plan", permission="read_only", timeout_s=900,
                log_path=self._logs(run_id, "plan") / f"{int(time.time())}.log"), stop=stop)
            if result is None or result.error_kind == "interrupted":
                if stop.is_set():
                    return
                self._close_run(run, "failed", f"No se pudo planificar: {problem}")
                mail.alert(self.store, run_id=run_id, text=f"No se pudo planificar: {problem}")
                return
            plan, errors, remarks = plans.check(result.data, roles=set(roles), packs={p.id for p in self.packs})
            if plan:
                break
            prompt += "\n\nYour previous plan was rejected. Fix this and answer with the whole plan again:\n" + "\n".join(
                f"- {e}" for e in errors)
        else:
            self._close_run(run, "failed", f"El plan no es válido: {'; '.join(errors[:3])}")
            mail.alert(self.store, run_id=run_id, text=f"El plan no es válido: {'; '.join(errors[:3])}")
            return
        git.run(tree, "reset", "--hard", "-q")
        git.run(tree, "clean", "-fdq")
        self.accept_plan(run, plan, remarks)

    def accept_plan(self, run: dict, plan: dict, remarks: list[str]) -> None:
        text = plans.render(plan, remarks, self.router.preview)
        with self.store.tx():
            self.store.execute("DELETE FROM tasks WHERE run_id=?", run["id"])
            for spec in plan["tasks"]:
                self.store.add_task(run["id"], spec)
            self.store.meta(f"plan:{run['id']}", text)
            level = self.store.run(run["id"])["level"]
            ask = level in ("L0", "L1") or level == "L2" and bool(plan["questions"])
            self.store.update("runs", run["id"], status="awaiting_plan" if ask else "running", title=io.clip(plan["summary"], 120))
        self.store.event("plan", f"Plan listo: {len(plan['tasks'])} tarea(s). " + ", ".join(t["key"] for t in plan["tasks"]), run["id"])
        if ask:
            mail.ask_human(self.store, run_id=run["id"], kind="plan", text=text, options=["aprobar", "cancelar"])

    # ================================================================ direction of a pack
    def _direction(self, run_id: str, value: dict | None = None) -> dict:
        """State of the choice: {} (nothing yet), todo, asking, chosen, or none when the pack goes on without it."""
        key = f"direction:{run_id}"
        if value is not None:
            self.store.meta(key, json.dumps(value, ensure_ascii=False))
        return json.loads(self.store.meta(key) or "{}")

    def _needs_direction(self, run: dict, task: dict) -> bool:
        pack = next((p for p in self.packs if p.direction and p.id not in run["prepared"] and self._uses(p, task)), None)
        if pack is None:
            return False
        state, name = self._direction(run["id"]), f"direction:{run['id']}"
        if state.get("status") in ("chosen", "none"):
            return False
        if state.get("status") != "asking" and name not in self.jobs:
            self._spawn(name, self._direct, run["id"], pack)
        reason = "Espera a que elijas una dirección" if state.get("status") == "asking" else "Se prepara la dirección visual"
        if task["reason"] != reason:
            self._set(task, reason=reason)
        return True

    def _pack_files(self, run: dict, pack) -> dict:
        logs = self._logs(run["id"], "packs")
        io.atomic_write_text(logs / "goal.txt", run["goal"])
        return {"goal_file": logs / "goal.txt", "history_file": paths.user_home() / f"pack-{pack.id}-history.json",
                "artifacts": logs, "answer_file": logs / f"direction-{pack.id}.json"}

    def _direct(self, run_id: str, pack) -> None:
        """Ask a model for options, check them with the pack, and let the person choose. Any failure falls back to `prepare`."""
        run, stop = self.store.run(run_id), self.jobs[f"direction:{run_id}"].stop
        with self.merge_lock:  # Another task may be creating the shared folder at this moment.
            tree = self._integration(run)
        state, spec, values = self._direction(run_id), pack.direction, self._pack_files(run, pack)

        def give_up(why: str) -> None:
            if not stop.is_set():
                self.store.event("direction", f"Sin propuesta de {pack.manifest['title']}: {io.clip(why, 200)}. Se usa la elección automática", run_id)
                self._direction(run_id, {"status": "none"})

        self.store.event("direction", "Buscando referencias y preparando la dirección", run_id)
        done = pack.direct("brief", tree, values)
        assignment = io.find_json_object(done.output) if done.code == 0 else None
        if not assignment:
            if done.code:
                give_up(done.output[-300:])
            else:
                self._direction(run_id, {"status": "none"})  # The project already has what it needs.
            return
        dynamic = f"Brief, in the person's words:\n{run['goal']}\n\n{assignment['text']}"
        if state.get("notes"):
            before = io.read_json(values["answer_file"], {})
            dynamic += f"\n\nYour previous proposal:\n{json.dumps(before, ensure_ascii=False)[:9000]}\n\nThe person answered:\n{state['notes']}"
        prompt = context.join((pack.path / spec["prompt"]).read_text(encoding="utf-8"), dynamic)
        for attempt in range(2):
            with review.workspace(tree, []) as folder:
                copies = []
                for image in assignment["images"]:
                    copies.append(str(folder / Path(image).name))
                    Path(copies[-1]).write_bytes(Path(image).read_bytes())
                result, problem = self._ask_model(run_id, None, "direction", lambda r: invoke.Turn(
                    prompt, folder, model=r.model, effort=r.effort, schema=str(pack.path / spec["schema"]), permission="read_only",
                    images=copies, timeout_s=900, log_path=self._logs(run_id, "packs") / f"{int(time.time())}_direction.log"),
                    work=(spec["work"], "advanced"), stop=stop)
            if stop.is_set():
                return
            if result is None or not result.ok:
                give_up(problem or "el modelo no respondió")
                return
            io.write_json(values["answer_file"], result.data)
            done = pack.direct("check", tree, values)
            if done.code == 0:
                break
            prompt += "\n\nYour answer was rejected. Fix this and answer with the whole object again:\n" + done.output[-2000:]
        else:
            give_up(done.output)
            return
        ask = io.find_json_object(done.output)
        state = {"pack": pack.id, "answer": str(values["answer_file"]), "options": ask["options"], "recommended": ask["recommended"]}
        if self.store.run(run_id)["level"] in ("L0", "L1"):
            text, options, built = ask["text"], ask["options"], self._prototypes(run_id, pack, tree, values, stop)
            if stop.is_set():
                return
            if built:  # What was not built can still be chosen by its number.
                state["prototypes"] = {str(b["choice"]): b["folder"] for b in built}
                if state["recommended"] not in [b["choice"] for b in built]:
                    state["recommended"] = built[0]["choice"]
                options = [ask["options"][b["choice"] - 1] for b in built]
                text = "Puedes probarlas antes de elegir. Ábrelas en el navegador:\n" + "\n".join(
                    f"- {ask['options'][b['choice'] - 1]}: {Path(b['open']).as_uri()}\n  {io.clip(b['summary'], 300)}" for b in built) + "\n\n" + text
            self._direction(run_id, {**state, "status": "asking"})
            mail.ask_human(self.store, run_id=run_id, kind="direction", text=text, options=options)
        else:
            self._direction(run_id, {**state, "status": "chosen", "choice": ask["recommended"]})
            self.store.event("direction", f"Dirección elegida: {ask['options'][ask['recommended'] - 1]}", run_id)

    def _prototypes(self, run_id: str, pack, tree: Path, values: dict, stop: threading.Event) -> list[dict]:
        """Small working versions of some options, made at the same time, so that a person chooses what they have tried and not a description.
        The pack says which ones and how; one that cannot be used is left out, and with none the choice is made as before."""
        spec = pack.direction
        if "prototype" not in spec or "prototype_check" not in spec:
            return []
        done = pack.direct("prototype", tree, values)
        pieces = (io.find_json_object(done.output) or {}).get("pieces", []) if done.code == 0 else []
        if not pieces:
            return []
        self.store.event("direction", f"Construyendo {len(pieces)} prototipos para que elijas probándolos", run_id)

        def build(piece: dict) -> dict | None:
            folder, prompt, summary = Path(piece["folder"]), piece["prompt"], ""
            for attempt in range(3):
                result, problem = self._ask_model(run_id, None, "prototype", lambda r: invoke.Turn(
                    prompt, folder, model=r.model, effort=r.effort, schema="worker_reply", permission=self.config["permissions"],
                    timeout_s=float(self.config["limits"]["task_timeout_m"]) * 60,
                    log_path=self._logs(run_id, "packs") / f"{int(time.time())}_prototype_{piece['choice']}.log"), work=(spec["work"], "advanced"), stop=stop)
                if stop.is_set():
                    return None
                if result is not None and result.ok:
                    summary = str((result.data or {}).get("summary") or "")
                elif not attempt:
                    problem and self.store.event("direction", f"Un prototipo no se ha podido hacer: {io.clip(problem, 160)}", run_id)
                    return None
                checked = pack.direct("prototype_check", folder, {**values, "artifacts": folder}, timeout=600)
                self.store.event("direction", f"Prototipo {piece['choice']}, vuelta {attempt + 1}: "
                                              + ("listo" if checked.code == 0 else io.clip(checked.output, 400)), run_id)
                if checked.code == 0:
                    break
                prompt = f"{piece['prompt']}\n\n# This folder already holds your version. It was rejected for this. Fix it, keeping what works:\n{checked.output[-3000:]}"
            file = folder / piece["open"]
            return {"choice": piece["choice"], "folder": str(folder), "open": str(file), "summary": summary} if file.is_file() else None

        with ThreadPoolExecutor(len(pieces)) as pool:
            return [b for b in pool.map(build, pieces) if b]

    # ================================================================ one worker turn
    def _set(self, task: dict, **values) -> bool:
        """Update a task unless a person cancelled it meanwhile."""
        with self.store.tx():
            now = self.store.task(task["id"])
            if not now or now["status"] == "cancelled":
                return False
            self.store.update("tasks", task["id"], **values)
            return True

    def _pause(self, task: dict, kind: str, text: str, options: list[str]) -> None:
        if self._set(task, status="waiting_human", reason=io.clip(text, 300), pid=None):
            mail.ask_human(self.store, run_id=task["run_id"], kind=kind, task_id=task["id"], sender=task["key"], text=text,
                           options=options)

    def _uses(self, pack, task: dict) -> bool:
        """Before there are changes, judge by the files the task says it will write."""
        return pack.applies(task, [s for s in task["scope"] if "." in s.rsplit("/", 1)[-1]])

    def _prepare(self, run: dict, task: dict) -> dict:
        """Give the worker an up-to-date folder. Returns the refreshed task."""
        with self.merge_lock:
            run = self.store.run(run["id"])
            tree = self._integration(run)
            for pack in self.packs:
                if pack.id in run["prepared"] or not self._uses(pack, task):
                    continue
                values, chosen = self._pack_files(run, pack), self._direction(run["id"])
                if chosen.get("status") == "chosen" and chosen["pack"] == pack.id:
                    pack.direct("apply", tree, {
                        **values, "choice": chosen["choice"], "note": chosen.get("note", ""),
                        "prototype": chosen.get("prototypes", {}).get(str(chosen["choice"]), "")})
                pack.hook("prepare", tree, values)  # Does nothing if the direction already left its result.
                if git.commit_all(tree, f"chore: preparar {pack.manifest['title']}"):
                    self.store.meta(f"good:{run['id']}", git.head(tree))
                run["prepared"].append(pack.id)
                self.store.update("runs", run["id"], prepared=run["prepared"])
            tip = git.head(tree)
            if not task["worktree"] or not Path(task["worktree"]).is_dir():
                branch = f"flock/{run['id']}/{task['key']}"
                path = worktrees.create(self.root, f"{run['id']}-{task['key']}", branch, run["branch"])
                self.store.update("tasks", task["id"], worktree=str(path), branch=branch, base_sha=tip, head_sha=git.head(path))
            elif task["summary"] and task["base_sha"] != tip and not git.changed_files(Path(task["worktree"]), "HEAD"):
                # Reopened after being merged: start from what the team has now.
                if not worktrees.sync(Path(task["worktree"]), run["branch"]):
                    self.store.update("tasks", task["id"], base_sha=tip, head_sha=git.head(Path(task["worktree"])))
        return self.store.task(task["id"])

    def _prompt(self, run: dict, task: dict, role: dict | None, inbox: list[dict], resumed: bool) -> str:
        letters = mail.render(inbox)
        if resumed:
            return context.worker_next(task, failure=task["failure"], mail=letters, note=task["note"])
        tree = Path(task["worktree"])
        used = [p for p in self.packs if self._uses(p, task)]
        logs = self._logs(run["id"], task["key"])
        values = gates.pack_values(task, [], logs)
        others = [t for t in self.store.tasks(run["id"]) if t["id"] != task["id"]]
        note = task["note"]
        if task["failure"]:
            note += f"\nWork already done in this folder did not pass this check. Look at `git diff`, then fix it:\n{task['failure']}"
        dynamic = context.worker_first(
            task, goal=run["goal"], mail=letters, note=note.strip(), env=self._environment(),
            team=[f"{t['key']} ({'finished' if t['status'] == 'done' else 'working or pending'}): {t['title']}"
                  + (f" [{', '.join(t['scope'][:4])}]" if t["scope"] else "") for t in others],
            done=[f"{t['key']}: {t['summary']}" for t in others if t["status"] == "done" and t["summary"]],
            repo_map=repo_map.build(tree, scope=task["scope"], max_chars=int(self.config["context"]["repo_map_chars"])),
            extra=[p.hook("context", tree, values) for p in used])
        return context.join(context.worker_static(role, used), dynamic)

    def _work(self, task_id: str, route: Route, why: str = "") -> None:
        job = self.jobs[f"task:{task_id}"]
        inbox, sessions = [], []
        try:
            task = self.store.task(task_id)
            run = self.store.run(task["run_id"])
            task = self._prepare(run, task)
            role = context.load_role(task["role"], self.root)
            resumed = bool(task["session_id"]) and task["session_account"] == route.account \
                and registry.get(route.tool)["capabilities"]["resume"]
            inbox = mail.take(self.store, run["id"], task["key"])
            prompt = self._prompt(run, task, role, inbox, resumed)
            self.store.event("turn", f"{task['key']} {'continúa' if resumed else 'empieza'} en {route}"
                                     + (" (modelo reforzado)" if task["escalated"] else "")
                                     + (f". No usa {why}" if why else ""), run["id"], task_id)

            def on_session(session: str) -> None:
                sessions.append(session)
                self.store.update("tasks", task_id, session_id=session, session_account=route.account)

            result = self._invoke(
                run["id"], task_id, "worker", route, invoke.Turn(
                    prompt, Path(task["worktree"]), model=route.model, effort=route.effort, schema="worker_reply",
                    session_id=task["session_id"] if resumed else None,
                    permission="read_only" if role and role["read_only"] else self.config["permissions"],
                    timeout_s=float(self.config["limits"]["task_timeout_m"]) * 60,
                    log_path=self._logs(run["id"], task["key"]) / f"{int(time.time())}.log"),
                escalated=bool(task["escalated"]), stop=job.stop, on_session=on_session,
                on_start=lambda pid: self.store.update("tasks", task_id, pid=pid),
                on_step=lambda step: self.store.update("tasks", task_id, step=step, step_at=time.time()))
        finally:
            self._release(route)
        self.store.update("tasks", task_id, pid=None)
        if result.ok:
            self._set(task, note="", failure="")
            self._reply(run, task, role, result)
            return
        if not sessions:
            mail.put_back(self.store, inbox)
        self._turn_failed(task, result, job.why)

    def _turn_failed(self, task: dict, result: invoke.TurnResult, why: str) -> None:
        kind = result.error_kind
        if kind == "interrupted":
            self._set(task, status="ready", note="" if why == "shutdown" else (
                "Your previous turn was interrupted by an urgent message. Check `git status` and `git diff` for partial "
                "edits before you answer or change direction."))
        elif result.wrong_model:  # Nothing ran, so nothing is lost: the next route on the list takes it, without spending an attempt.
            self._set(task, status="ready", wake_at=0)
        elif kind in ("quota", "auth", "cli_missing"):
            # Another account cannot open this session: it starts fresh, on top of the partial work.
            self._set(task, status="ready", wake_at=0, session_id=None, session_account=None, note=(
                "Another agent started this task and had to stop. Its partial work is in this folder: check `git status` "
                "and `git diff`, keep what is good and finish."))
        else:
            attempt = task["attempt"] + 1
            text = f"{task['key']}: el agente falló ({kind}): {io.clip(result.error, 300)}"
            self.store.event("error", text, task["run_id"], task["id"])
            values = {"attempt": attempt, "wake_at": time.time() + (0 if kind == "timeout" else 10 * attempt),
                      "note": "Your previous turn ended early. Check `git status` and `git diff`, then finish the task."
                              + (" It ran out of time: work in smaller steps." if kind == "timeout" else "")}
            if kind == "unknown" and attempt > 1:
                values |= {"session_id": None, "session_account": None}  # The conversation itself may be the problem.
            self._set(task, **values)
            if attempt >= int(self.config["limits"]["max_attempts"]):
                self._stalled(task, text)
            else:
                self._set(task, status="ready")

    def _reply(self, run: dict, task: dict, role: dict | None, result: invoke.TurnResult) -> None:
        reply = result.data if isinstance(result.data, dict) and result.data.get("status") else {
            "status": "done", "summary": io.clip(result.text, 600)}
        summary = str(reply.get("summary") or "").strip()[:3000]
        if preview := reply.get("preview"):
            if isinstance(preview, dict) and preview.get("command"):
                self._set(task, preview=preview)
        for m in reply.get("messages") or []:
            if isinstance(m, dict) and str(m.get("text") or "").strip():
                self._deliver(run, task, m)
        status, level = reply["status"], self.store.run(run["id"])["level"]
        if status == "question" and isinstance(reply.get("question"), dict) and reply["question"].get("text"):
            question = reply["question"]
            if level == "L3":
                mail.send(self.store, run_id=run["id"], sender="flock", to=task["key"], type="decision",
                          text="No human is available. Take the option you recommend, note it in summary, and finish.")
                self._set(task, status="ready")
            else:
                self._pause(task, "worker", question["text"], [str(o) for o in question.get("options") or []][:4])
        elif status == "waiting":
            self._set(task, status="waiting_mail", reason=io.clip(summary, 200) or "Espera respuesta de otro agente")
        elif status == "blocked" and self._worth_continuing(task):
            self.store.event("nudge", f"{task['key']} se ha parado antes de terminar: {summary}. Se le pide que siga", run["id"], task["id"])
            self._set(task, status="ready", attempt=task["attempt"] + 1, escalated=1, note=(
                "You answered blocked. Unfinished work is not a blocker: continue from where you are and finish the whole task in this turn. "
                "Answer blocked again only if something outside your control makes it impossible, and name it."))
        elif status == "blocked":
            self._stalled(task, f"{task['key']} no puede seguir: {summary}")
        else:
            self._set(task, status="to_check", summary=summary, step="comprobando")

    def _worth_continuing(self, task: dict) -> bool:
        """Cheaper models say blocked when they only stopped early. Go on while the files keep changing, or once if not."""
        now = hashlib.sha1(git.snapshot_diff(Path(task["worktree"]), task["base_sha"]).encode()).hexdigest()
        before = self.store.meta(f"tree:{task['id']}")
        self.store.meta(f"tree:{task['id']}", now)
        return now != before and task["attempt"] < int(self.config["limits"]["max_attempts"]) - 1

    def _deliver(self, run: dict, task: dict, m: dict) -> None:
        to, kind = str(m.get("to") or "human").strip().lstrip("@").lower(), m.get("type")
        if to == task["key"]:
            return
        kind = kind if kind in ("request", "answer", "decision", "fyi") else "fyi"
        if kind in ("request", "answer") and to not in ("human", "all"):
            limit = int(self.config["limits"]["max_echo"])
            if mail.round_trips(self.store, run["id"], task["key"], to) >= limit:
                # Two agents that keep replying to each other spend tokens and settle nothing.
                self.store.event("echo", f"{task['key']} y {to} llevan {limit} idas y vueltas: se corta el hilo", run["id"], task["id"])
                kind = "decision"
        mail.send(self.store, run_id=run["id"], sender=task["key"], to=to, type=kind, text=str(m["text"]), task_id=task["id"],
                  artifact=task["branch"])

    # ================================================================ checks
    def _record(self, task: dict, res: dict) -> None:
        self.store.insert("gates", ts=time.time(), run_id=task["run_id"], task_id=task["id"], gate=res["gate"],
                          verdict=res["verdict"], result=res)
        if res["verdict"] == "SKIPPED" and res["skip_reason"]:
            self.store.event("skipped", f"{task['key']}: {res['gate']} omitida, {res['skip_reason']}", task["run_id"], task["id"])
        else:
            first = res["issues"][0]["message"] if res["issues"] and not gate.passed(res) else ""
            self.store.event("gate", f"{task['key']}: {res['gate']} {res['verdict']}" + (f" · {first}" if first else ""),
                             task["run_id"], task["id"])

    def _check(self, task_id: str) -> None:
        task = self.store.task(task_id)
        run, role = self.store.run(task["run_id"]), context.load_role(task["role"], self.root)
        if not self._set(task, status="checking"):
            return
        tree, base = Path(task["worktree"]), task["base_sha"]
        if role and role["read_only"]:
            git.run(tree, "reset", "--hard", "-q", task["head_sha"])
            git.run(tree, "clean", "-fdq")
            self._done(task)
            return
        if left := worktrees.unresolved(tree):
            self._gate_failed(task, gate.result("merge", "FAIL", "Quedan conflictos sin resolver", issues=[
                gate.issue("merge.markers", "The file still has conflict markers", file=f) for f in left]))
            return
        if not git.changed_files(tree, base):
            may_be_empty = "1" in (self.store.meta(f"merged:{task_id}"), self.store.meta(f"optional:{task_id}"))
            if may_be_empty or task["attempt"]:
                self._done(task)  # It only had to answer, or it insists that nothing is missing.
            else:
                self._gate_failed(task, gate.result("changes", "FAIL", "You reported done but no file changed. If nothing is "
                                                                       "needed, say why in summary and answer done again."))
            return
        logs = self._logs(run["id"], task["key"])
        results = gates.run(tree, base, task, self.config, self.packs, logs, delegated=self._delegated(task),
                            on_gate=lambda name: self.store.update("tasks", task_id, step=f"comprobando {name}", step_at=time.time()))
        for res in results:
            self._record(task, res)
        if gate.blocks(results[-1]):
            self._gate_failed(task, results[-1])
            return
        self._commit(task, tree)
        looks, versions = self._looks(task, base)
        now = git.out(tree, "rev-parse", "HEAD^{tree}").strip()
        # With the limit reached, or an author who insists on the same work, another review would add nothing.
        if looks <= self._rounds(run["id"]) and not (versions and versions[-1]["tree"] == now):
            failed, looked = [], False
            for res in self._reviews(run, task, tree, base, results):
                self._record(task, res)
                looked = looked or res["verdict"] in ("PASS", "FAIL")
                failed += [res] if res["verdict"] == "FAIL" else []
            issues = [i for r in failed for i in r["issues"]]
            if looked:
                versions.append({"sha": git.head(tree), "tree": now, "base": base, "ts": time.time(), "look": looks + 1, "issues": issues,
                                 "score": [sum(i["severity"] == s for i in issues) for s in ("P0", "P1")]})
                self.store.meta(f"looks:{task_id}", json.dumps({"looks": looks + 1, "ts": time.time(), "versions": versions}))
            if failed and self._worth_another(run, versions):  # Every reviewer has spoken: the author fixes everything in one go.
                self._gate_failed(task, failed[0] if len(failed) == 1 else gate.result(
                    " + ".join(r["gate"] for r in failed), "FAIL", "\n".join(r["summary"] for r in failed), issues=issues), looks=looks + 1)
                return
            if failed:
                self._keep_best(task, tree, versions)
        if self.store.run(run["id"])["level"] == "L0":
            stat = _stat(tree, base)
            self._pause(task, "delivery", f"{task['key']} está lista: {task['summary']}\n{stat}\nRevisa con: flk diff {task['key']}",
                        ["aprobar", "saltar"])
        else:
            self._set(task, status="approved")

    def _delegated(self, task: dict) -> frozenset[str]:
        """Packs that the plan gave to other tasks and not to this one. Touching one of their files must not make this task
        answer for how the product looks: its author may not even be allowed to change what would be judged. Cheap checks
        of its own files still run."""
        planned = {p for other in self.store.tasks(task["run_id"]) if other["id"] != task["id"] for p in other["packs"] or []}
        return frozenset(planned - set(task["packs"] or []))

    def _rounds(self, run_id: str) -> int:
        """Corrections after a review, at most. The work is looked at once more than that, so the last one is not taken on trust."""
        return int(self.store.meta(f"rounds:{run_id}") or self.config["critic"]["rounds"])

    def _looks(self, task: dict, base: str) -> tuple[int, list[dict]]:
        """How many times this task was reviewed since a person last wrote to it, and the versions that it may still go back to:
        those that start from the same work and already include every message its author has read."""
        past = json.loads(self.store.meta(f"looks:{task['id']}") or '{"looks": 0, "ts": 0, "versions": []}')
        mails = self.store.all("SELECT sender, delivered_at FROM messages WHERE run_id=? AND recipient=? AND delivered_at IS NOT NULL",
                               task["run_id"], task["key"])
        read = max((m["delivered_at"] for m in mails), default=0)
        asked = max((m["delivered_at"] for m in mails if m["sender"] == mail.HUMAN), default=0)
        return 0 if asked > past["ts"] else past["looks"], [v for v in past["versions"] if v["base"] == base and v["ts"] > read]

    def _worth_another(self, run: dict, versions: list[dict]) -> bool:
        """No when the corrections are used up, when the last one made things worse or when it changed nothing for the reviewers."""
        last, before = versions[-1], versions[:-1]
        if last["look"] > self._rounds(run["id"]):
            return False
        return not before or (last["score"] <= min(v["score"] for v in before)
                              and [i["message"] for i in last["issues"]] != [i["message"] for i in before[-1]["issues"]])

    def _keep_best(self, task: dict, tree: Path, versions: list[dict]) -> None:
        """Deliver the version with the fewest serious findings, the newest among equals, and say what is left in it."""
        best = min(reversed(versions), key=lambda v: v["score"])
        if best is not versions[-1]:
            git.run(tree, "reset", "--hard", "-q", best["sha"])
            git.run(tree, "clean", "-fdq")
            self.store.update("tasks", task["id"], head_sha=best["sha"])
            self.store.event("review", f"{task['key']}: la última corrección era peor. Se entrega la versión {versions.index(best) + 1} de "
                                       f"{len(versions)}", task["run_id"], task["id"])
        left = "\n".join(gate.issue_line(i) for i in best["issues"])
        self.store.update("tasks", task["id"], summary=f"{task['summary']}\nLa revisión aún pide:\n{left}")

    def _commit(self, task: dict, tree: Path) -> None:
        """One clean commit per task, whatever the number of attempts and even if the agent committed on its own."""
        base, merging = task["base_sha"], git.ok(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD")
        if not merging and git.ok(tree, "merge-base", "--is-ancestor", base, "HEAD") \
                and not git.out(tree, "rev-list", "--merges", f"{base}..HEAD"):
            git.run(tree, "reset", "--soft", base)
        git.commit_all(tree, f"{task['title']}\n\nFlock-Task: {task['key']}")
        self.store.update("tasks", task["id"], head_sha=git.head(tree))

    def _reviews(self, run: dict, task: dict, tree: Path, base: str, results: list[dict]):
        """Model reviews of one task: those of its packs and, if configured, the code critic."""
        mode = self.config["critic"]["mode"]
        if mode == "off":
            return
        changed = git.changed_files(tree, base)
        delegated = self._delegated(task)
        yield from self._pack_reviews(run, task, tree, [p for p in self.packs if p.id not in delegated and p.applies(task, changed)],
                                      results)
        if mode == "task":
            prompt, names = review.code_prompt(tree, base, task["what"], task["acceptance"])
            yield self._review(run, task, "critic", prompt, tree, names, [])

    def _pack_reviews(self, run: dict, task: dict | None, tree: Path, packs: list, results: list[dict]):
        if self.config["critic"]["mode"] == "off":
            return
        for pack, spec in [(p, s) for p in packs for s in p.gates if s["stage"] == "llm"]:
            source = next((r for r in results if r["gate"] == spec.get("images_from")), None)
            images = [p for p in (source or {}).get("evidence_paths", []) if Path(p).is_file() and fnmatch(Path(p).name, spec.get("images", "*"))]
            if source is not None and not images:
                yield gate.result(spec["id"], "SKIPPED", skip_reason="no hay capturas")
                continue
            design = next((tree / f for f in pack.protected if (tree / f).is_file()), None)
            rubric = "\n\n".join((pack.path / f).read_text(encoding="utf-8") for f in (spec["rubric"], *spec.get("attach", [])))
            prompt = review.blind_prompt(rubric, run["goal"]) if spec.get("blind") else review.visual_prompt(
                rubric, run["goal"], design.read_text(encoding="utf-8") if design else "", (source or {}).get("summary", ""))
            yield self._review(run, task, spec["id"], prompt, tree, [], images)

    def _review(self, run: dict, task: dict | None, name: str, prompt: str, tree: Path, files: list[str], images: list[str]) -> dict:
        if task:
            self.store.update("tasks", task["id"], step=f"revisión {name}", step_at=time.time())
        # A second opinion is worth more from another vendor than the one that wrote most of the change.
        writers = Counter(t["tool"] for t in self.store.all(
            "SELECT tool FROM turns WHERE run_id=? AND kind='worker' AND (? IS NULL OR task_id=?)",
            run["id"], task and task["id"], task and task["id"]))
        author = writers.most_common(1)[0][0] if writers else None
        logs = self._logs(run["id"], task["key"] if task else "final")
        with review.workspace(tree, files) as folder:
            copies = []
            for n, image in enumerate(images):  # Some CLIs only open files inside their own folder.
                copy = folder / f"screenshot-{n + 1}{Path(image).suffix}"
                copy.write_bytes(Path(image).read_bytes())
                copies.append(str(copy))
            result, problem = self._ask_model(run["id"], task["id"] if task else None, "review", lambda r: invoke.Turn(
                prompt, folder, model=r.model, effort=r.effort, schema="review", permission="read_only", images=copies,
                timeout_s=600, log_path=logs / f"{int(time.time())}_{io.slugify(name)}.log"), avoid_tool=author, insist=review.INSIST)
        if result is None or not result.ok:
            return gate.result(name, "ESCALATE", f"No hubo revisión: {problem}")
        return review.to_gate(name, result.data, duration_s=result.duration_s, cost_usd=0.0)

    def _gate_failed(self, task: dict, res: dict, *, looks: int = 0) -> None:
        """Send the failure back to the same worker, with a stronger model, until it stops making progress.
        `looks`: reviews so far. They have their own limit and are not failed attempts."""
        text, limits = gate.render(res), self.config["limits"]
        rules = {i["rule"] for i in res["issues"]}
        if res["verdict"] == "ABORT":
            if self._set(task, status="waiting_human", reason=text[:300], failure=text):
                mail.alert(self.store, run_id=task["run_id"], task_id=task["id"], sender=task["key"], text=(
                    f"{task['key']} ha roto una regla de seguridad. No se ha guardado nada en Git.\n{text}\n"
                    "Al confirmar, el agente recibirá este aviso para corregirlo."))
            return
        strikes = task["scope_strikes"] + ("guard.scope" in rules)
        mark = compact.fingerprint(text)
        same = task["same_errors"] + 1 if mark == task["fingerprint"] and not looks else 1
        attempt = task["attempt"] + 1
        self._set(task, attempt=attempt, same_errors=same, fingerprint=mark, scope_strikes=strikes, failure=text,
                  escalated=int(bool(task["escalated"]) or "guard.scope" not in rules))
        if "guard.scope" in rules and strikes >= 3:
            self._stalled(task, f"{task['key']} insiste en tocar archivos fuera de su scope.\n{text}")
        elif same >= int(limits["max_identical_errors"]):
            self._stalled(task, f"{task['key']} repite el mismo error {same} veces.\n{text}")
        elif not looks and attempt >= int(limits["max_attempts"]) + self._looks(task, task["base_sha"])[0]:
            self._stalled(task, f"{task['key']} no pasa las comprobaciones tras {attempt} intentos.\n{text}")
        else:
            self._set(task, status="ready", wake_at=0)

    def _stalled(self, task: dict, text: str) -> None:
        if self.store.run(task["run_id"])["level"] == "L3":
            self._set(task, status="failed", reason=io.clip(text, 500))
            self.store.event("failed", text, task["run_id"], task["id"])
        else:
            self._pause(task, "stalled", text + "\nPuedes responder con una indicación para el agente.",
                        ["reintentar", "saltar", "parar"])

    # ================================================================ integration
    def _done(self, task: dict) -> None:
        if self._set(task, status="done", reason="", step="", failure="", note=""):
            self.store.event("done", f"{task['key']} terminada. {task['summary']}", task["run_id"], task["id"])

    def _integrate(self, task_id: str) -> None:
        """Merge into the run's branch, prove that everything still works together, or undo it."""
        task = self.store.task(task_id)
        if not self._set(task, status="integrating", step="integrando", step_at=time.time()):
            return
        with self.merge_lock:
            run = self.store.run(task["run_id"])
            tree, own = self._integration(run), Path(task["worktree"])
            before = git.head(tree)
            files = worktrees.merge(tree, task["branch"], f"Integrar {task['key']}: {task['title']}")
            if files:
                worktrees.sync(own, run["branch"])
                self.store.event("conflict", f"{task['key']} choca con el trabajo de otra tarea en {', '.join(files[:5])}", run["id"], task_id)
                self._set(task, status="ready", base_sha=before, head_sha=git.head(own), failure=(
                    "Another task changed the same files. A merge is in progress in your folder: open these files, resolve the "
                    "conflict markers keeping both intentions, and run the verify commands. Do not commit.\n"
                    + "\n".join(f"- {f}" for f in files)))
                return
            done = [t for t in self.store.tasks(run["id"]) if t["status"] == "done"]
            others = [c for t in done for c in t["verify"]]
            # With nobody else's changes in between, this exact tree has already passed the task's own checks.
            alone = before == task["base_sha"]
            cmds = _dedupe([*([] if alone else [*self.config["verify"]["commands"], *task["verify"]]), *others])
            res = gate.result("integration", "PASS")
            if cmds:
                logs = self._logs(run["id"], "integration")
                error = commands.setup(tree, self.config["verify"], logs)
                res = gate.result("integration", "FAIL", error, issues=[gate.issue("setup.failed", error[:300])]) if error else \
                    commands.verify(cmds, tree, self.config["verify"], logs, limits=self.config["context"], name="integration")
                self._record(task, res)
            if not gate.passed(res):
                git.run(tree, "reset", "--hard", "-q", before)
                worktrees.sync(own, run["branch"])
                self.store.update("tasks", task_id, base_sha=before, head_sha=git.head(own))
                res["summary"] = ("Your change passes on its own, but fails together with the finished work of the team, which "
                                  "is now in your folder.\n" + res["summary"])
                self._gate_failed(self.store.task(task_id), res)
                return
            tip = git.head(tree)
            self.store.meta(f"good:{run['id']}", tip)
            self.store.meta(f"merged:{task_id}", "1")
            self.store.update("tasks", task_id, base_sha=task["head_sha"])
        self._done(task)

    # ================================================================ finish
    def _finish(self, run_id: str) -> None:
        run = self.store.run(run_id)
        tasks = self.store.tasks(run_id)
        done = [t for t in tasks if t["status"] == "done"]
        tree = self._integration(run)
        stat = _stat(tree, run["base_sha"])
        if not done:
            self._close_run(run, "failed", "Ninguna tarea terminó: " + "; ".join(t["reason"] for t in tasks if t["reason"])[:300])
            return
        verdict = ""
        if stat and not self._packs_on_the_whole(run, tree, done):
            return
        if stat and not run["reviewed"] and self.config["critic"]["mode"] == "final":
            self.store.update("runs", run_id, reviewed=1)
            if sum(_changed_lines(tree, run["base_sha"])) >= SMALL_DIFF:
                self.store.event("review", "Revisión final del conjunto", run_id)
                prompt, names = review.code_prompt(tree, run["base_sha"], run["goal"], [a for t in done for a in t["acceptance"]],
                                                   notes=[t["summary"] for t in done])
                res = self._review(run, None, "critic", prompt, tree, names, [])
                self.store.insert("gates", ts=time.time(), run_id=run_id, task_id=None, gate="critic", verdict=res["verdict"], result=res)
                self.store.event("gate", f"revisión final: {res['verdict']} · {res['summary']}", run_id)
                if self.store.run(run_id)["status"] != "running":
                    return
                if res["verdict"] == "FAIL":
                    self._fix(run, "revision", "Corregir lo que encontró la revisión final", sender="reviewer", issues=res["issues"],
                              what="An independent review of the finished work found this. Fix what is right. If a finding is wrong, "
                                   "leave the code as it is and say why in summary.")
                    return
                verdict = f"\nRevisión independiente: {res['summary']}"
        missing = [t for t in tasks if t["status"] != "done"]
        lines = [f"- {t['key']}: {t['summary']}" for t in done] + [f"- {t['key']}: SIN TERMINAR. {t['reason']}" for t in missing]
        summary = "\n".join(lines) + (f"\n{stat}" if stat else "\nSin cambios en los archivos.") + verdict
        self.store.update("runs", run_id, summary=summary)
        if not stat:
            self._close_run(run, "done", summary)
        else:
            self._ask_merge(self.store.run(run_id))

    def _packs_on_the_whole(self, run: dict, tree: Path, done: list[dict]) -> bool:
        """Run pack checks on the finished product when a task could not do it alone: a page whose server was
        another task, for example. Problems go to whoever did that part. False if there is something to fix."""
        changed = git.changed_files(tree, run["base_sha"])
        preview = next((t["preview"] for t in reversed(done) if t["preview"]), None)
        for pack in self.packs:
            owners = [t for t in done if pack.applies(t, git.out(
                self.root, "diff", "--name-only", f"{run['base_sha']}...{t['branch']}").splitlines() if t["branch"] else [])]
            specs = [s for s in pack.gates if s["stage"] == "runtime"]
            seen = {g["gate"] for g in self.store.all("SELECT gate FROM gates WHERE run_id=? AND verdict='PASS'", run["id"])}
            rounds = int(self.store.meta(f"whole:{run['id']}:{pack.id}") or 0)
            if not owners or not specs or all(s["id"] in seen for s in specs) or rounds > self._rounds(run["id"]):
                continue
            self.store.meta(f"whole:{run['id']}:{pack.id}", str(rounds + 1))
            self.store.event("review", f"Comprobando el resultado completo: {pack.manifest['title'].lower()}", run["id"])
            logs = self._logs(run["id"], "final")
            whole = {"key": "final", "title": run["title"], "what": run["goal"], "packs": [pack.id], "preview": preview}
            values, results = gates.pack_values(whole, changed, logs), []
            commands.setup(tree, self.config["verify"], logs)
            for spec in specs:
                results.append(pack.run_gate(spec, tree, values))
            results += [r for r in self._pack_reviews(run, None, tree, [pack], results) if r]
            git.run(tree, "clean", "-fdq")
            for res in results:
                self.store.insert("gates", ts=time.time(), run_id=run["id"], task_id=None, gate=res["gate"], verdict=res["verdict"], result=res)
                self.store.event("gate", f"resultado completo: {res['gate']} {res['verdict']}"
                                 + (f" · {res['skip_reason']}" if res["verdict"] == "SKIPPED" else f" · {res['summary']}"), run["id"])
            bad = [r for r in results if gate.blocks(r)]
            if bad and rounds >= self._rounds(run["id"]):
                self.store.event("review", "El resultado completo aún tiene avisos y no quedan vueltas: "
                                 + "; ".join(r["summary"] for r in bad), run["id"])
            elif bad:
                owner = next((t for t in reversed(owners) if pack.id in t["packs"]), owners[-1])
                if preview:
                    self.store.update("tasks", owner["id"], preview=preview)
                mail.send(self.store, run_id=run["id"], sender="reviewer", to=owner["key"], type="feedback", task_id=owner["id"], text=(
                    "Your part was checked inside the finished product, which is now in your folder. Fix this and finish:\n"
                    + "\n".join(gate.render(r) for r in bad)))
                return False
        return True

    def _ask_merge(self, run: dict, problem: str = "") -> None:
        self.store.update("runs", run["id"], status="review")
        mail.ask_human(self.store, run_id=run["id"], kind="merge", options=["fusionar", "ahora no"], text=(
            (problem + "\n\n" if problem else "") + f"Trabajo listo en la rama {run['branch']}.\n{run['summary']}\n"
            f"Fusiona en {run['base_branch']} o escribe qué cambiarías."))

    def _close_run(self, run: dict, status: str, summary: str) -> None:
        self._stop_jobs(lambda key: key.startswith("task:"), "cancel")
        close_run(self.store, run, status, summary)


def _changed_lines(tree: Path, base: str) -> tuple[int, int]:
    rows = [r.split("\t") for r in git.out(tree, "diff", "--numstat", base, "HEAD").splitlines()]
    return sum(int(r[0]) for r in rows if r[0] != "-"), sum(int(r[1]) for r in rows if r[1] != "-")


def _stat(tree: Path, base: str) -> str:
    """'3 archivos cambiados, +48 −12', or '' without changes."""
    count = len(git.out(tree, "diff", "--name-only", base, "HEAD").splitlines())
    added, gone = _changed_lines(tree, base)
    return f"{count} archivo{'s' if count > 1 else ''} cambiado{'s' if count > 1 else ''}, +{added} −{gone}" if count else ""


def _dedupe(items) -> list[list[str]]:
    return [list(t) for t in dict.fromkeys(tuple(i) for i in items)]


def close_run(store: Store, run: dict, status: str, summary: str) -> None:
    with store.tx():
        store.update("runs", run["id"], status=status, summary=summary, finished_at=time.time())
        mail.cancel_questions(store, run["id"])
        for t in store.tasks(run["id"]):
            if t["status"] not in CLOSED:
                store.update("tasks", t["id"], status="cancelled")
        store.event("run", f"{ {'merged': 'Fusionado', 'cancelled': 'Cancelado', 'failed': 'No se pudo terminar', 'done': 'Terminado'}.get(status, status)}. {summary}", run["id"])


def merge_run(store: Store, root: Path, run: dict) -> str:
    """The only place that writes to the user's branch, and only when a person asks for it."""
    current = git.out(root, "rev-parse", "--abbrev-ref", "HEAD")
    if current != run["base_branch"]:
        raise ValueError(f"Estás en la rama {current}. Cambia a {run['base_branch']} y repite: flk merge")
    dirty = set(git.changed_files(root, "HEAD"))
    touched = set(git.out(root, "diff", "--name-only", f"{run['base_sha']}...{run['branch']}").splitlines())
    if clash := sorted(dirty & touched):
        raise ValueError(f"Tienes cambios sin guardar en archivos que se van a fusionar: {', '.join(clash[:5])}")
    files = worktrees.merge(root, run["branch"], f"{io.clip(run['title'] or 'Flock', 72)}\n\nFlock-Run: {run['id']}")
    if files:
        raise ValueError(f"Conflicto con cambios nuevos en {run['base_branch']}: {', '.join(files[:5])}. No se ha cambiado nada")
    sha = git.head(root)
    close_run(store, run, "merged", run["summary"] or "")
    clean_run(store, root, run)
    return sha


def clean_run(store: Store, root: Path, run: dict) -> None:
    """Remove worktrees. Branches go only if their work is already in the base branch."""
    for t in store.tasks(run["id"]):
        merged = t["branch"] and git.ok(root, "merge-base", "--is-ancestor", t["branch"], "HEAD")
        worktrees.remove(root, t["worktree"], t["branch"] if merged else None)
        store.update("tasks", t["id"], worktree=None)
    merged = git.ok(root, "merge-base", "--is-ancestor", run["branch"], "HEAD")
    worktrees.remove(root, run["worktree"], run["branch"] if merged else None)
    store.update("runs", run["id"], worktree=None)
