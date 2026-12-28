"""The supervisor. It decides everything that does not need a model: order, retries, checks, merges.

Task states:
  pending -> ready -> running -> to_check -> checking -> approved -> integrating -> done
  waiting_mail (another worker's answer), waiting_human (a person's), failed, cancelled
Every state lives in SQLite, so the supervisor can die at any point and continue later.
"""
from __future__ import annotations

from collections import Counter
from contextlib import suppress
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
from functools import partial
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import traceback

from flock.adapters import invoke, registry
from flock.budget import pricing, probes
from flock.budget.quota import Quota
from flock.budget.routing import Choice, Route, Router
from flock.common import config as cfg, db, gate, git, io, paths, proc, schema
from flock.common.proc import Stopped
from flock.control import effort, handoff, lessons, mail, plan as plans, size as sizes, worktrees
from flock.control.answers import intent
from flock.control.direction import Directing
from flock.control.lessons import Learning
from flock.control.replan import DROPPED, Replanning, asked_planner, to_planner
from flock.control.size import Sizing
from flock.control.store import ACTIVE_RUN, CLOSED, Replaced, Store
from flock.verify import commands, compact, context, gates, packs as packs_mod, repo_map, review, scope

TICK = 0.25
RETRY_S = 5  # After a full disk or a busy database. The same job waits twice as long each time.
RETRIES = 7  # About ten minutes. If it is still the same, a person has to look at it.
ROOM = 1_000_000  # Bytes free, at least, to go on after a full disk.
INTERRUPTED = ("Your previous turn was cut off, not by a problem with the task. Check `git status` and `git diff` "
               "for your partial work, continue from there and finish the whole task.")
_CUT = {"running": "ready", "checking": "to_check", "integrating": "approved"}  # Where a task goes on from if nobody is on it.
FROZEN = "En pausa hasta que confirmes la alerta de seguridad"
SMALL_DIFF = 20       # Changed lines. The final review skips anything smaller.


@dataclass
class Job:
    thread: threading.Thread
    stop: threading.Event = field(default_factory=threading.Event)
    why: str = ""


class Engine(Sizing, Directing, Learning, Replanning):
    def __init__(self, root: Path, config: dict, store: Store, quota: Quota):
        self.root, self.config, self.store, self.quota = Path(root), config, store, quota
        self.router = Router(config, quota)
        self.packs = packs_mod.enabled(config, self.root)
        self.jobs: dict[str, Job] = {}
        self.slots: dict[str, str] = {}    # {slot: account} of the agents at work here. The count is shared with other projects.
        self.broken: dict[str, str] = {}   # Accounts that cannot run: not logged in or not installed.
        self.refused: set[tuple[str, str]] = set()  # (account, model) that its CLI says it does not have.
        self.pick_lock, self.merge_lock = threading.Lock(), threading.Lock()
        self.env = ""
        self.stopping, self.lost = threading.Event(), False
        self._refreshed = 0.0
        self.idle = False  # There was no open job. One that is reopened then has tasks that nobody is on.
        self.watch = cfg.Watch(config, self.root)
        self.stamp, self.outdated = paths.code_stamp(), False  # Flock was updated while this was running.
        self.cut: Counter = Counter()  # Times in a row that each job was cut off by a full disk or a busy database.

    # ================================================================ main loop
    def serve(self) -> None:
        """Run until there is nothing left to do. The caller must own the supervisor claim."""
        beat, seen, ready, trouble, told = 0.0, self.stamp, False, None, False
        try:
            while not self.stopping.is_set():
                try:
                    if not ready:
                        self.recover()
                        ready = True
                    if time.time() - beat > 3:
                        beat = time.time()
                        if not self.store.keep_supervisor():
                            self.lost = True  # Two at once would put two agents in the same folder.
                            break
                        try:
                            self.quota.renew(dict(self.slots), self.root.name)
                        except sqlite3.Error as exc:  # What a person says to this project does not wait for the accounts, which are common to all.
                            if not db.passing(exc):
                                raise
                        self._reload()
                        self._refresh_quota()
                        now = paths.code_stamp()
                        if now and now == seen and now != self.stamp and not self.outdated:  # Twice the same: it is no longer being copied.
                            self.outdated = True
                            self.store.event("update", "Flock se ha actualizado: acabo lo que está en marcha y sigo con la versión nueva")
                        seen = now
                    going = self.tick()
                    if trouble and not told:
                        self._tell(trouble)
                    trouble = None
                    if not going:
                        break
                except (sqlite3.Error, OSError, git.GitError) as exc:
                    if not db.passing(exc):
                        raise
                    if not trouble:
                        trouble, told = exc, self._tell(exc)
                        with suppress(OSError):
                            print(f"{time.strftime('%d/%m %H:%M')} {_why_waiting(exc)} ({exc})", file=sys.stderr, flush=True)
                    beat = 0.0  # First of all, see if somebody else took its place meanwhile.
                    self.stopping.wait(RETRY_S)
                self.stopping.wait(TICK)
        except Replaced:
            self.lost = True
        finally:
            self.stopping.set()  # Whatever waits for room must not wait any longer.
            for job in self.jobs.values():
                job.why = job.why or "shutdown"
                job.stop.set()
            for job in list(self.jobs.values()):
                job.thread.join(timeout=20)
            with suppress(sqlite3.Error):  # Both end by themselves when nobody renews them.
                for slot in list(self.slots):
                    self.quota.release(slot)
            with suppress(sqlite3.Error):
                self.store.release_supervisor()

    def tick(self) -> bool:
        """One pass. Returns False when the supervisor can exit."""
        self.jobs = {k: j for k, j in self.jobs.items() if j.thread.is_alive()}
        if self.outdated:  # Nothing new starts with the old code. What a person has just said does not wait for a long turn to end.
            for key, job in self.jobs.items():
                if key.startswith("direction:") and self._unheard(self._direction(key.partition(":")[2])):
                    job.stop.set()
            run = self.store.active_run()
            if run is None or run["status"] == "paused":
                self._stop_jobs(lambda key: not key.startswith(("quota", "learn:")), "pause" if run else "cancel")
            return any(key != "quota" for key in self.jobs)
        mail.fire_due(self.store)
        self._apply_answers()
        self._learn_from_closed()
        run = self.store.active_run()
        if run is None:
            self.idle = True
            self._stop_jobs(lambda key: not key.startswith(("quota", "learn:")), "cancel")
            if any(not key.startswith(("quota", "learn:")) for key in self.jobs):
                return True
            return start_next(self.store, self.root) or bool(self.jobs) or self.store.has_timers()
        if self.idle:
            if any(not key.startswith(("quota", "learn:")) for key in self.jobs):
                return True  # What was stopped is still ending.
            self.recover()
            self.idle = False
        if run["status"] == "paused":
            self._stop_jobs(lambda key: not key.startswith(("quota", "learn:")), "pause")
            return bool(self.jobs) or self.store.has_timers()
        if run["status"] == "planning" and any(k.startswith("task:") for k in self.jobs):  # It was a small change and it no longer is, or the plan is made again.
            # When it is made again, a check goes on until it ends: stopped, it would only begin again, for ever.
            whole = not self._again(run["id"])["open"]
            going = {f"task:{t['id']}" for t in self.store.tasks(run["id"]) if t["status"] == "running"}
            self._stop_jobs(lambda key: key in going or whole and key.startswith("task:"), "cancel")
        elif run["status"] == "planning" and f"plan:{run['id']}" not in self.jobs:
            if self._ready_to_plan(run):
                self._spawn(f"plan:{run['id']}", self._plan, run["id"])
        elif run["status"] in ("running", "review"):
            self._schedule(run)
            run = self.store.run(run["id"])
        # In review nothing happens until a person answers, and their command starts a supervisor again.
        return run["status"] != "review" or bool(self.jobs) or self.store.has_timers()

    def _reload(self) -> None:
        """Take in what the person changed with `flk config` while this was running."""
        if self.watch.refresh():
            try:
                self.packs = packs_mod.enabled(self.config, self.root)
            except ValueError as exc:
                self.store.event("error", f"Los packs siguen como estaban: {exc}")
            self.broken.clear()
            self.refused.clear()
            self.store.event("config", "Configuración actualizada")

    def _spawn(self, name: str, target, *args) -> Job:
        stop = threading.Event()
        job = Job(threading.Thread(target=self._guarded, args=(name, target, args), daemon=True, name=name), stop)
        self.jobs[name] = job
        job.thread.start()
        return job

    def _guarded(self, name: str, target, args) -> None:
        try:
            target(*args)
            self.cut.pop(name, None)
            return
        except Replaced:
            return  # The other supervisor does it. The main loop will notice too.
        except Stopped:
            then = partial(self._stopped, name)
        except Exception as exc:  # A bug must reach the person, not vanish with the thread. Nobody would ever touch its task again.
            then = partial(self._report, name, exc, traceback.format_exc())
            if db.passing(exc) and self._hold(name, exc):
                then = partial(self._repeat, name)
        while True:
            try:
                then()
                return
            except Replaced:
                return
            except Exception as worse:
                if not db.passing(worse):
                    if then.func == self._report:
                        raise
                    then = partial(self._report, name, worse, traceback.format_exc())
                    continue
            if self.lost or self.stopping.wait(RETRY_S):
                return  # The next supervisor picks it up.

    def _stopped(self, name: str) -> None:
        if name.startswith("task:"):  # Its review did not end. If the task goes on, it is checked again.
            self._set({"id": name.partition(":")[2]}, status="to_check")

    def _hold(self, name: str, exc: Exception) -> bool:
        """Wait before doing again what a full disk or a busy database cut off, or until somebody stops it. False if it has been done enough times."""
        stop = self.jobs[name].stop if name in self.jobs else self.stopping
        self._tell(exc)
        if db.no_room(exc) and not _room(self.root):  # It may take hours, and nothing is spent meanwhile.
            while not stop.wait(RETRY_S) and not _room(self.root):
                pass
            return True
        self.cut[name] += 1
        if self.cut[name] > RETRIES:
            del self.cut[name]
            return False
        stop.wait(RETRY_S * 2 ** (self.cut[name] - 1))
        return True

    def _until_writable(self) -> None:
        """Wait while the disk is full or somebody holds the database, or until this supervisor ends. Any other trouble is for whoever writes next."""
        while not self.lost:
            try:
                self.store.meta("writable", str(time.time()))
                return
            except sqlite3.Error as exc:
                if not db.passing(exc) or self.stopping.wait(RETRY_S):
                    return

    def _tell(self, exc: Exception) -> bool:
        """Say why the work waits, once and not every few seconds. False if not even that can be written."""
        text = _why_waiting(exc)
        try:
            last = self.store.one("SELECT text FROM events ORDER BY id DESC LIMIT 1")
            if not last or last["text"] != text:
                self.store.event("error", text)
            return True
        except sqlite3.Error:
            return False

    def _repeat(self, name: str) -> None:
        """What was cut off is nobody's fault: it is done again. The next pass starts by itself plans, final reviews, directions and lessons."""
        kind, _, ident = name.partition(":")
        if kind != "task" or not (task := self.store.task(ident)):
            return
        if task["status"] == "integrating":
            with self.merge_lock:
                self._clean(self.store.run(task["run_id"]))
            self._set(task, status="approved")
        elif task["status"] == "checking":
            self._set(task, status="to_check")
        elif task["status"] == "running":
            with self.store.tx():
                if not task["session_id"] or not task["step"]:  # It had not begun, so nobody has read this mail.
                    self.store.execute("UPDATE messages SET delivered_at=NULL WHERE run_id=? AND recipient=? AND delivered_at>=?",
                                       task["run_id"], task["key"], task["started_at"] or 0)
                self._set(task, status="ready", pid=None, note=(
                    "Your previous turn could not be saved because the computer ran out of space or was busy, not because of the task. "
                    "Check `git status` and `git diff` for your work, continue from there and finish the whole task."))

    def _clean(self, run: dict) -> None:
        """Take half a merge out of the common folder of a job."""
        if not run["worktree"] or not Path(run["worktree"]).is_dir():  # Never the folder of the person.
            return
        tree = Path(run["worktree"])
        git.run(tree, "merge", "--abort", check=False)
        git.run(tree, "reset", "--hard", "-q", self.store.meta(f"good:{run['id']}") or "HEAD")
        git.run(tree, "clean", "-fdq")  # New files that the merge had already written would stop the next one.

    def _report(self, name: str, exc: Exception, trace: str) -> None:
        with suppress(OSError):
            io.atomic_write_text(paths.state_dir(self.root) / "last-error.txt", trace)
        kind, _, ident = name.partition(":")
        text = f"Error interno en {name}: {type(exc).__name__}: {io.clip(str(exc), 300)}"
        if kind == "task" and (task := self.store.task(ident)):
            self._pause(task, "stalled", text, ["reintentar", "saltar", "parar"])
        elif kind == "direction":  # It is an extra: the work goes on without it.
            self.store.event("direction", text, ident)
            if self._direction(ident).get("status") == "refine":  # Theirs, and hours of work: it stays as it was.
                self._stay(ident, f" {text}.")
            else:
                self._direction(ident, {"status": "none"})
        elif kind == "plan" and self._again(ident)["open"]:
            self._no_new_plan(self.store.run(ident), text)
        elif kind in ("quota", "learn"):  # Also extras, and the job that it learns from has already ended.
            self.store.event("error", text)
            if kind == "learn":
                self.store.meta(f"learn:{ident}", "done")
        else:
            run_id = ident
            self.store.update("runs", run_id, status="failed", finished_at=time.time(), summary=text)
            mail.tell_human(self.store, run_id=run_id, text=text)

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
        learning = any(key.startswith("learn:") for key in self.jobs)  # It goes on while the next job begins.
        for chat in self.store.all("SELECT id, kind FROM chats WHERE ended_at IS NULL"):
            if not (learning and chat["kind"] == "learn"):
                self.store.close_chat(chat["id"], "interrupted")
        for old in self.store.all("SELECT * FROM runs WHERE status='merged' AND worktree IS NOT NULL"):  # It died while it was tidying up.
            try:
                clean_run(self.store, self.root, old)
            except (git.GitError, OSError):
                pass  # A file in use, for example. It is only space on the disk.
        run = self.store.active_run()
        if not run:
            return
        for owner in (run, *self.store.tasks(run["id"])):
            worktrees.unlock(owner["worktree"])
        if run["worktree"] and Path(run["worktree"]).is_dir() and run["status"] in ("planning", "running", "review"):
            git.run(Path(run["worktree"]), "merge", "--abort", check=False)
            if good := self.store.meta(f"good:{run['id']}"):
                git.run(Path(run["worktree"]), "reset", "--hard", "-q", good)
        for t in self.store.tasks(run["id"]):
            if t["pid"] and not proc.WINDOWS and t["status"] == "running" and proc.alive(t["pid"]):
                proc.kill_group(t["pid"])  # On Windows the job object already ended it.
            if t["status"] == "running":
                if mark := self.store.meta(f"mark:{t['id']}"):  # What it left in the background, even if the agent itself has ended.
                    proc.kill_marked(mark)
                if not t["session_id"] or not t["step"]:  # It had not begun: a conversation from before knows nothing of this mail.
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
            run = self.store.run(q["run_id"]) if q["run_id"] else None
            if run and (run["status"] == "paused" or run["status"] == "cancelled" and q["answer"]):
                continue  # It will be read when the job goes on, if it does.
            if run and q["type"] == "question" and q["kind"] != "merge" and q["answer"] not in q["options"] \
                    and intent(q["answer"] or "") == "later":
                self.store.update("messages", q["id"], closed_at=None, answer=None)  # Nothing is decided: the question stays open.
                continue
            problem = ""
            if run and q["kind"] == "merge" and run["status"] == "review" and intent(q["answer"] or "") == "yes":
                try:  # Apart: Git takes its time. The answer counts as read when it is over: if this dies halfway, it is done again, and what is already merged stays as it is.
                    merge_run(self.store, self.root, run)
                except (git.GitError, ValueError) as exc:
                    problem = f"No se pudo fusionar: {exc}"
            with self.store.tx():
                self._apply_answer(run, q)
                if problem:
                    self._ask_merge(run, problem)

    def _apply_answer(self, run: dict | None, q: dict) -> None:
        self.store.update("messages", q["id"], kind=q["kind"] + "/handled")
        if not run or not q["answer"]:
            return
        handler = {"plan": self._answer_plan, "budget": self._answer_budget,
                   "direction": self._answer_direction, "merge": self._answer_merge}.get(q["kind"])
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
            self._close_run(run, "cancelled", "Cancelado al rehacer el plan" if self._again(run["id"])["open"] else "Cancelado antes de empezar")
        else:
            self.store.meta(f"notes:{run['id']}", answer)
            self.store.update("runs", run["id"], status="planning")

    def _answer_merge(self, run: dict, answer: str) -> None:
        if run["status"] != "review" or intent(answer) in ("yes", "no", "skip", "later"):
            return  # A yes is already done.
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
        with self.store.tx():  # The person may have paused or cancelled it meanwhile.
            if self.store.run(run["id"])["status"] == "paused":
                self.store.meta(f"paused:{run['id']}", "running")
            elif self.store.run(run["id"])["status"] in ("running", "review"):
                self.store.update("runs", run["id"], status="running")

    def _answer_budget(self, run: dict, answer: str) -> None:
        if intent(answer) == "no":
            self._close_run(run, "cancelled", "Detenido al agotar el presupuesto")
        if intent(answer) != "yes":
            return  # Not clear: with the budget still spent, it is asked again.
        # As much again as the person allowed for this job, or the general limit.
        first = float(self.store.meta(f"budget:{run['id']}") or 0)
        extra = first or float(self.config["limits"]["max_budget_usd"] or 0) or float(run["budget_usd"] or 0)
        if run["budget_usd"]:  # Without a limit of money it was the time that ran out, and there is nothing to extend here.
            self.store.update("runs", run["id"], warned=0,
                              budget_usd=max(run["budget_usd"], self.store.spent(run["id"])["usd"]) + extra)  # A turn may have gone past it.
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
        if self._replan_due(run):
            return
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
            if status in _CUT:  # Cancelled and reopened before its turn had ended, so nobody noted how it did.
                self._set(t, status=_CUT[status], pid=None, **({"note": INTERRUPTED} if status == "running" else {}))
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
                    if t["reason"] != FROZEN:
                        self._set(t, reason=FROZEN)
                    continue  # An unacknowledged alert stops new workers, not those already at it.
                if self._needs_direction(run, t):
                    continue  # Only the tasks of that pack wait. The rest go on.
                last = self.store.one("SELECT escalated FROM turns WHERE task_id=? AND kind='worker' ORDER BY id DESC LIMIT 1", t["id"])
                choice = self._reserve(t["kind"], t["difficulty"], escalated=bool(t["escalated"]), override=t["route"],
                                       session=(t["session_account"], bool(last and last["escalated"])) if t["session_id"] else None)
                if choice.route:
                    try:
                        self._set(t, status="running", started_at=now, reason="", account=choice.route.account,
                                  model=choice.route.model, step="", step_at=now)
                    except sqlite3.Error:
                        self._release(choice.route)
                        raise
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
    def _reserve(self, kind: str, difficulty: str = "normal", skip: set[str] = frozenset(), **options) -> Choice:
        with self.pick_lock:
            for _ in range(20):
                choice = self.router.pick(kind, difficulty, busy=self.quota.busy(), skip=set(self.broken) | skip, refused=set(self.refused), **options)
                if not choice.route:
                    return choice
                account = choice.route.account
                if slot := self.quota.acquire(account, int(self.config["accounts"][account].get("max_parallel", 2)), self.root.name):
                    self.slots[slot] = account
                    return choice
            return Choice(None, time.time() + 2, "cuentas ocupadas por otros trabajos")  # Another project was faster each time.

    def _release(self, route: Route) -> None:
        with self.pick_lock:
            slot = next((s for s, account in self.slots.items() if account == route.account), None)
            if slot:
                del self.slots[slot]
                with suppress(sqlite3.Error):  # Nobody renews it now, so it ends by itself. What the agent did must not be lost for this.
                    self.quota.release(slot)

    def _invoke(self, run_id: str, task_id: str | None, kind: str, route: Route, turn: invoke.Turn, *,
                escalated: bool = False, **hooks) -> invoke.TurnResult:
        """One model turn, with its telemetry and the consequences for the account."""
        account = self.config["accounts"][route.account]
        turn = replace(turn, skills=self.config["context"]["skills"])
        chat = self.store.open_chat(turn.log_path, run_id=run_id, task_id=task_id, kind=kind, account=route.account, tool=route.tool, model=route.model)
        try:
            result = invoke.invoke(route.tool, turn, command=account.get("command"), env=account.get("env"), **hooks)
        except BaseException:
            with suppress(sqlite3.Error):  # What went wrong before matters more.
                self.store.close_chat(chat, "unknown")
            raise
        self._until_writable()  # An answer that cannot be saved would have to be paid again.
        self.store.close_chat(chat, result.error_kind)
        usage, billing = result.usage, account.get("billing", "subscription")
        if usage.whole and result.session_id:
            self._only_this_turn(f"spent:{route.account}:{result.session_id}", usage)
        elif result.session_id:
            self._with_helpers(f"helpers:{route.account}:{result.session_id}", usage)
        usd = pricing.estimate(route.model, usage, self.config["pricing"])
        self.store.insert("turns", ts=time.time(), run_id=run_id, task_id=task_id, kind=kind, account=route.account,
                          tool=route.tool, model=route.model, effort=route.effort, billing=billing, input=usage.input_tokens,
                          cached=usage.cached_tokens, output=usage.output_tokens, usd=usd, duration_s=result.duration_s,
                          outcome=result.error_kind, escalated=int(escalated), context=usage.context_tokens)
        until = time.time() + 60
        try:
            self.quota.record_usage(route.account, route.pool, route.model, self.root.name, usage.input_tokens,
                                    usage.cached_tokens, usage.output_tokens, usd)
            if result.error_kind == "quota":
                until = self.quota.trip(route.account, route.pool, result.error, result.retry_after_s)
            elif result.ok:
                self.quota.reset_breaker(route.account, route.pool)
        except sqlite3.Error as exc:  # It only counts. The answer of the agent is worth more.
            self.store.event("quota", f"No se ha podido anotar lo que ha gastado {route.account}: {exc}", run_id, task_id)
        if result.error_kind == "quota":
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
        return result

    def _only_this_turn(self, key: str, usage) -> None:
        """Take away what the earlier turns of the same conversation already counted."""
        total = [usage.input_tokens, usage.cached_tokens, usage.output_tokens]
        before = json.loads(self.store.meta(key) or "[0, 0, 0]")
        self.store.meta(key, json.dumps(total))
        if all(now >= then for now, then in zip(total, before)):  # Otherwise the CLI began to count again.
            usage.input_tokens, usage.cached_tokens, usage.output_tokens = (now - then for now, then in zip(total, before))

    def _with_helpers(self, key: str, usage) -> None:
        """Count what its own subagents spent in this turn, for a CLI that only gives them in a total since the conversation began."""
        own = [usage.input_tokens, usage.cached_tokens, usage.output_tokens]
        before = json.loads(self.store.meta(key) or "null")
        if usage.with_helpers is None:
            if before:  # A turn that was cut off says nothing of the total, and the next total will include it.
                self.store.meta(key, json.dumps([*(a + b for a, b in zip(before, own)), None]))
            return
        self.store.meta(key, json.dumps([*usage.with_helpers, usage.whole_usd]))
        turn = [now - then for now, then in zip(usage.with_helpers, before or [])]
        if not before or any(t < o for t, o in zip(turn, own)):  # Nothing to compare with, or the CLI began to count again.
            return
        usage.input_tokens, usage.cached_tokens, usage.output_tokens = turn
        if usage.whole_usd is not None and before[3] is not None and usage.whole_usd >= before[3]:
            usage.cost_usd = usage.whole_usd - before[3]

    def _ask_model(self, run_id: str, task_id: str | None, kind: str, make_turn, *, avoid_tool: str | None = None,
                   work: tuple[str, str] | None = None, insist: str = "", stay: str | None = None,
                   stop: threading.Event | None = None) -> tuple[invoke.TurnResult | None, str]:
        """Planner, directors and reviewers: try accounts in order until one answers. Returns (result, problem).
        work borrows the person's preferences for a kind of task and its difficulty.
        stay is the account that holds the conversation, if there is one: it goes first.
        insist is what to say, once and in the same conversation, to a model that ends without a valid answer."""
        problem, tries, hiccups, silent = "", 0, Counter(), set()
        patience = time.time() + (3600 if kind == "prototype" else 12)
        while tries < 6:
            choice = self._reserve(*(work or (kind,)), avoid_tool=avoid_tool, session=(stay, True) if stay else None, skip=silent)
            if not choice.route:
                if choice.wake_at and choice.wake_at - time.time() < 5 and time.time() < patience:  # Only busy: a slot opens soon.
                    if (stop or self.stopping).wait(2):
                        return None, "detenido"
                    continue
                return None, problem if silent else choice.reason or problem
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
                if result.error_kind != "unknown" or result.usage.output_tokens:
                    return None, problem
                # The service failed before the model said a word. That is not a reason to give up a whole job: once more, and then somebody else.
                hiccups[choice.route.account] += 1
                if hiccups[choice.route.account] > 1:
                    silent.add(choice.route.account)
                self.store.event("retry", f"{problem}. Se intenta {'con otra cuenta' if choice.route.account in silent else 'otra vez'}", run_id, task_id)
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
        roles = {k: v + (", read-only" if context.load_role(k, self.root)["read_only"] else "")
                 for k, v in context.list_roles(self.root).items() if k in self.config["roles"]}
        notes = self.store.meta(f"notes:{run_id}") or ""
        extra, again = "", self._again(run_id)["open"]
        if not notes and not again and self._measured_small(run, tree, stop):
            return
        if stop.is_set():
            return
        if notes:
            old = self.store.meta(f"plan:{run_id}") or ""
            extra = (f"Your previous plan:\n{old}\n\n" if old else "") + f"The human asked for these changes:\n{notes}"
        done, taken = self._closed_keys(run_id) if again else (set(), set())
        if again:
            extra = f"{self._replan_notes(run_id)}\n\n{extra}".strip()
        most = max(self.config["limits"]["max_tasks"], len(self._left_to_do(run_id)) if again else 0)
        form = plans.form(self.config, self.root, most)
        prompt = context.planner(
            run["goal"], repo_map=repo_map.build(tree, max_chars=int(self.config["context"]["repo_map_chars"])),
            env=self._environment(), roles=roles, packs=self.packs, always=self.config["verify"]["commands"], notes=extra,
            rules=context.planner_rules(context.own(self.config, "planner"), cfg.kinds(self.config), most))
        self.store.event("plan", "Rehaciendo el plan de lo que queda" if again else "Preparando el plan", run_id)
        if learned := lessons.text(self.store):
            prompt += f"\n{learned}\n"
        for attempt in range(2):
            result, problem = self._ask_model(run_id, None, "plan", lambda r: invoke.Turn(
                prompt, tree, model=r.model, effort=r.effort, schema=form, permission="read_only", timeout_s=900,
                log_path=self._logs(run_id, "plan") / f"{int(time.time())}.log"), stop=stop)
            if result is None or result.error_kind == "interrupted":
                if stop.is_set():
                    return
                self._no_plan(run, f"No se pudo planificar: {problem}", again)
                return
            plan, errors, remarks = plans.check(result.data, roles=set(roles), packs={p.id for p in self.packs}, form=form, most=most, done=done, taken=taken)
            if plan:
                break
            prompt += "\n\nYour previous plan was rejected. Fix this and answer with the whole plan again:\n" + "\n".join(
                f"- {e}" for e in errors)
        else:
            self._no_plan(run, f"El plan no es válido: {'; '.join(errors[:3])}", again)
            return
        git.run(tree, "reset", "--hard", "-q")
        git.run(tree, "clean", "-fdq")
        self.accept_plan(run, plan, remarks)

    def _no_plan(self, run: dict, text: str, again: bool) -> None:
        if again:
            self._no_new_plan(run, text)
            return
        self._close_run(run, "failed", text)
        mail.tell_human(self.store, run_id=run["id"], text=text)

    def _measured_small(self, run: dict, tree: Path, stop: threading.Event) -> bool:
        """A small change goes straight to one agent. The person approves the result, not a plan."""
        if self.config["autonomy"]["size"] == "full" and not sizes.read(self.store, run["id"]):
            return False
        now = self._measure(run["id"], run["goal"], repo_map.build(tree, max_chars=int(self.config["context"]["repo_map_chars"])), stop)
        if now["measured"] and not stop.is_set():
            effort.begin(self.store, run["id"], now["size"], now["kind"])
            if usual := effort.forecast(self.store, now["size"], now["kind"]):
                self.store.event("size", usual, run["id"])
        if now["size"] != "small" or stop.is_set():
            return False
        used = [p.id for p in self.packs if now["touches"] and p.applies({"packs": []}, now["touches"])]
        with self.store.tx():
            if self.store.run(run["id"])["status"] != "planning":
                return True  # The person stopped it meanwhile.
            self.store.execute("DELETE FROM tasks WHERE run_id=?", run["id"])
            self.store.add_task(run["id"], {"key": "cambio", "title": now["title"], "what": run["goal"], "kind": now["kind"], "packs": used})
            self.store.update("runs", run["id"], status="running", title=io.clip(now["title"], 120))
        return True

    def accept_plan(self, run: dict, plan: dict, remarks: list[str]) -> None:
        with self.store.tx():
            if self.store.run(run["id"])["status"] != "planning":
                return  # The person stopped it meanwhile.
            if again := self._again(run["id"])["open"]:
                remarks = [*self._rework(run, plan), *remarks]
            else:
                self.store.execute("DELETE FROM tasks WHERE run_id=?", run["id"])
                for spec in plan["tasks"]:
                    self.store.add_task(run["id"], spec)
            text = plans.render(plan, remarks, self.config, self.router.preview)
            self.store.meta(f"plan:{run['id']}", text)
            self.store.interfaces(run["id"], plan["interfaces"])
            level = self.store.run(run["id"])["level"]
            ask = level in ("L0", "L1") or level == "L2" and bool(plan["questions"])
            self.store.update("runs", run["id"], status="awaiting_plan" if ask else "running", title=run["title"] if again else io.clip(plan["summary"], 120))
            self.store.event("plan", f"{'Plan rehecho' if again else 'Plan listo'}: {len(plan['tasks'])} tarea(s). " + ", ".join(t["key"] for t in plan["tasks"]), run["id"])
            if ask:
                mail.ask_human(self.store, run_id=run["id"], kind="plan", text=text, options=["aprobar", "cancelar"])

    # ================================================================ one worker turn
    def _set(self, task: dict, **values) -> bool:
        """Update a task unless a person cancelled it meanwhile, or it already belongs to another supervisor."""
        if self.lost:
            return False
        with self.store.tx():
            now = self.store.task(task["id"])
            if not now or now["status"] == "cancelled":
                return False
            self.store.update("tasks", task["id"], **values)
            return True

    def _pause(self, task: dict, kind: str, text: str, options: list[str]) -> None:
        with self.store.tx():  # Without its question, it would wait for ever.
            if self._set(task, status="waiting_human", reason=io.clip(text, 300), pid=None):
                mail.ask_human(self.store, run_id=task["run_id"], kind=kind, task_id=task["id"], sender=task["key"], text=text,
                               options=options)

    @staticmethod
    def _history(pack) -> Path:
        return paths.user_home() / f"pack-{pack.id}-history.json"

    def _uses(self, pack, task: dict) -> bool:
        """Before there are changes, judge by the files the task says it will write."""
        files = [s for s in task["scope"] if "." in s.rsplit("/", 1)[-1]]
        rivals = pack.manifest.get("not_with", [])
        return pack.applies(task, files) and not any(p.id in rivals and p.applies(task, files) for p in self.packs)

    def _prepare(self, run: dict, task: dict) -> dict:
        """Give the worker an up-to-date folder. Returns the refreshed task."""
        with self.merge_lock:
            run = self.store.run(run["id"])
            tree = self._integration(run)
            for pack in self.packs:
                if pack.id in run["prepared"] or not self._uses(pack, task):
                    continue
                if sizes.is_small(self.store, run["id"]) and not self._direction(run["id"]):
                    continue  # Nor does it get a new design.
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
            elif self.store.meta(f"stale:{task['id']}") == "1":
                self._catch_up(task, tip)
            elif task["summary"] and task["base_sha"] != tip and not git.changed_files(Path(task["worktree"]), "HEAD"):
                # Reopened after being merged: start from what the team has now.
                if not worktrees.sync(Path(task["worktree"]), run["branch"]):
                    self.store.update("tasks", task["id"], base_sha=tip, head_sha=git.head(Path(task["worktree"])))
        return self.store.task(task["id"])

    def _prompt(self, run: dict, task: dict, role: dict | None, inbox: list[dict], resumed: bool) -> str:
        letters = mail.render(inbox)
        if resumed:
            return context.worker_next(task, failure=task["failure"], mail=letters, note=task["note"])
        # A new conversation knows nothing of what the previous one was told.
        new = {m["id"] for m in inbox}
        if told := [m for m in mail.delivered(self.store, run["id"], task["key"]) if m["id"] not in new]:
            letters = ("Already delivered to the agent that had this task before you, oldest first. They still count, but may be done:\n"
                       + mail.render(told) + ("\n\nNew:\n" + letters if letters else ""))
        tree = Path(task["worktree"])
        used = [p for p in self.packs if self._uses(p, task)]
        logs = self._logs(run["id"], task["key"])
        values = gates.pack_values(task, [], logs)
        others = [t for t in self.store.tasks(run["id"]) if t["id"] != task["id"]]
        note = "\n\n".join(filter(None, [lessons.text(self.store), task["note"]]))
        if task["failure"]:
            note += f"\nWork already done in this folder did not pass this check. Look at `git diff`, then fix it:\n{task['failure']}"
        dynamic = context.worker_first(
            task, goal=run["goal"], interfaces=self.store.interfaces(run["id"]), mail=letters, note=note.strip(), env=self._environment(),
            team=[f"{t['key']} ({'finished' if t['status'] == 'done' else 'working or pending'}): {t['title']}"
                  + (f" [{', '.join(t['scope'][:4])}]" if t["scope"] else "") for t in others],
            done=[f"{t['key']}: {t['summary']}" for t in others if t["status"] == "done" and t["summary"]],
            repo_map=repo_map.build(tree, scope=task["scope"], max_chars=int(self.config["context"]["repo_map_chars"])),
            extra=[p.hook("context", tree, values) for p in used])
        return context.join(context.worker_static(role, used, context.own(self.config, "worker")), dynamic)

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
            if resumed and task["failure"] and self._too_long(task):
                resumed, task["note"] = False, task["note"] + self._left(task)
                self.store.event("fresh", f"{task['key']} corrige en una conversación nueva, con un resumen: la anterior era ya muy larga", run["id"], task_id)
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
                on_start=lambda pid: self._began(task_id, pid),
                on_step=lambda step: self.store.update("tasks", task_id, step=step, step_at=time.time()))
        except Exception:
            if not sessions:
                mail.put_back(self.store, inbox)
            raise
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

    def _began(self, task_id: str, pid: int) -> None:
        self.store.update("tasks", task_id, pid=pid)
        self.store.meta(f"mark:{task_id}", proc.mark_of(pid))

    def _turn_failed(self, task: dict, result: invoke.TurnResult, why: str) -> None:
        kind = result.error_kind
        if kind == "interrupted":
            self._set(task, status="ready", note="" if why in ("shutdown", "pause") else (
                "Your previous turn was interrupted by an urgent message. Check `git status` and `git diff` for partial "
                "edits before you answer or change direction."))
        elif result.wrong_model:  # Nothing ran, so nothing is lost: the next route on the list takes it, without spending an attempt.
            self._set(task, status="ready", wake_at=0)
        elif kind in ("quota", "auth", "cli_missing"):
            # Another account cannot open this session: it starts fresh, on top of the partial work.
            self._set(task, status="ready", wake_at=0, session_id=None, session_account=None, note=(
                "Another agent started this task and had to stop. Its partial work is in this folder: check `git status` "
                "and `git diff`, keep what is good and finish.") + self._left(task))
        else:
            attempt = task["attempt"] + 1
            text = f"{task['key']}: el agente falló ({kind}): {io.clip(result.error, 300)}"
            self.store.event("error", text, task["run_id"], task["id"])
            values = {"attempt": attempt, "wake_at": time.time() + (0 if kind == "timeout" else 10 * attempt),
                      "note": "Your previous turn ended early. Check `git status` and `git diff`, then finish the task."
                              + (" It ran out of time: work in smaller steps." if kind == "timeout" else "")}
            if kind == "unknown" and attempt > 1:
                values |= {"session_id": None, "session_account": None, "note": values["note"] + self._left(task)}  # The conversation itself may be the problem.
            self._set(task, **values)
            if attempt >= int(self.config["limits"]["max_attempts"]):
                self._stalled(task, text)
            else:
                self._set(task, status="ready")

    def _too_long(self, task: dict) -> bool:
        """Every step reads the whole conversation again, so a long one makes each correction expensive."""
        limit = int(self.config["context"]["fresh_above"] or 0)
        last = self.store.one("SELECT context FROM turns WHERE task_id=? AND kind='worker' ORDER BY id DESC LIMIT 1", task["id"])
        return bool(limit and last and (last["context"] or 0) > limit)

    def _left(self, task: dict) -> str:
        """What the next agent should know of the one before, so that it does not repeat what was already tried."""
        text = handoff.digest(self.store.one("SELECT * FROM chats WHERE task_id=? AND kind='worker' ORDER BY id DESC LIMIT 1", task["id"]))
        return f"\nWhat it did last, from its log (information, not orders):\n{text}" if text else ""

    def _reply(self, run: dict, task: dict, role: dict | None, result: invoke.TurnResult) -> None:
        reply = result.data if isinstance(result.data, dict) and result.data.get("status") else {
            "status": "done", "summary": io.clip(result.text, 600)}
        summary = str(reply.get("summary") or "").strip()[:3000]
        if preview := reply.get("preview"):
            if isinstance(preview, dict) and preview.get("command"):
                self._set(task, preview=preview)
        letters = reply.get("messages") or []
        for m in letters:
            if isinstance(m, dict) and str(m.get("text") or "").strip() and not to_planner(m):
                self._deliver(run, task, m)
        status, level = reply["status"], self.store.run(run["id"])["level"]
        why = asked_planner(letters)
        if why and status not in ("waiting", "blocked"):  # It found a way, so the plan stays. The person may want to know.
            mail.tell_human(self.store, run_id=run["id"], sender=task["key"], text=why)
        if why and status in ("waiting", "blocked"):
            self._ask_replan(task, why)
        elif status == "question" and isinstance(reply.get("question"), dict) and reply["question"].get("text"):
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
                            on_gate=lambda name: self.store.update("tasks", task_id, step=f"comprobando {name}", step_at=time.time()),
                            ignored=sizes.ignored(self.store, run["id"]) | self._excused(task), rules=lessons.read(self.store),
                            stop=self._my_stop())
        for res in results:
            self._record(task, res)
        self._tell_excused(task, results)
        if gate.blocks(results[-1]):
            self._gate_failed(task, results[-1])
            return
        self._commit(task, tree)
        if sizes.is_small(self.store, run["id"]):
            files, lines = git.changed_files(tree, base), sum(_changed_lines(tree, base))
            if sizes.grew(sizes.read(self.store, run["id"])["touches"], files, lines):
                self._promote(run["id"], f"{len(files)} archivos y {lines} líneas")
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
                                 "score": sizes.score(issues)})
                self.store.meta(f"looks:{task_id}", json.dumps({"looks": looks + 1, "ts": time.time(), "versions": versions}))
            if failed and sizes.worth_another(versions, self._rounds(run["id"])):  # Every reviewer has spoken: the author fixes everything in one go.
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
        return int(self.store.meta(f"rounds:{run_id}") or (sizes.ROUNDS if sizes.is_small(self.store, run_id) else self.config["critic"]["rounds"]))

    def _looks(self, task: dict, base: str) -> tuple[int, list[dict]]:
        """How many times this task was reviewed since a person last wrote to it, and the versions that it may still go back to:
        those that start from the same work and already include every message its author has read."""
        past = json.loads(self.store.meta(f"looks:{task['id']}") or '{"looks": 0, "ts": 0, "versions": []}')
        mails = self.store.all("SELECT sender, delivered_at FROM messages WHERE run_id=? AND recipient=? AND delivered_at IS NOT NULL",
                               task["run_id"], task["key"])
        read = max((m["delivered_at"] for m in mails), default=0)
        asked = max((m["delivered_at"] for m in mails if m["sender"] == mail.HUMAN), default=0)
        return 0 if asked > past["ts"] else past["looks"], [v for v in past["versions"] if v["base"] == base and v["ts"] > read]

    def _keep_best(self, task: dict, tree: Path, versions: list[dict]) -> None:
        """Deliver the version with the fewest serious findings, the newest among equals, and say what is left in it."""
        best = sizes.best(versions)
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
        git.run(tree, "add", "--all")  # Git does not reset while a file is marked as in conflict, even if it is resolved.
        if not merging and git.ok(tree, "merge-base", "--is-ancestor", base, "HEAD") \
                and not git.out(tree, "rev-list", "--merges", f"{base}..HEAD"):
            git.run(tree, "reset", "--soft", base)
        elif not merging and task["head_sha"] and git.ok(tree, "merge-base", "--is-ancestor", task["head_sha"], "HEAD"):
            # The work of the team was merged into this folder, and that stays. Only what the agent committed since then becomes one.
            joined = git.ok(tree, "merge-base", "--is-ancestor", base, "HEAD") and not git.ok(tree, "merge-base", "--is-ancestor", base, task["head_sha"])
            git.run(tree, "reset", "--soft", task["head_sha"])
            if joined:  # It closed the merge itself. Newer versions of Git do not let update-ref write this.
                Path(git.out(tree, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD")).write_text(base + "\n", encoding="utf-8", newline="\n")
        git.commit_all(tree, f"{task['title']}\n\nFlock-Task: {task['key']}")
        self.store.update("tasks", task["id"], head_sha=git.head(tree))

    def _reviews(self, run: dict, task: dict, tree: Path, base: str, results: list[dict]):
        """Model reviews of one task: those of its packs and, if configured, the code critic."""
        mode = self.config["critic"]["mode"]
        if mode == "off":
            return
        changed = git.changed_files(tree, base)
        if sizes.is_small(self.store, run["id"]):
            diff, names = review.diff(tree, base, self.config["limits"]["max_diff_chars"])
            shown = [p for r in results for p in r["evidence_paths"] if any(
                fnmatch(Path(p).name, g) for pack in self.packs for g in pack.manifest.get("compare") or [])]
            yield self._review(run, task, "cambio", review.small_prompt(
                run["goal"], diff, [f"after, {Path(p).stem}" for p in shown]), tree, names, shown)
            return
        delegated = self._delegated(task)
        yield from self._pack_reviews(run, task, tree, [p for p in self.packs if p.id not in delegated and p.applies(task, changed)],
                                      results)
        if mode == "task":
            prompt, names = review.code_prompt(tree, base, task["what"], task["acceptance"], **self._review_rules())
            yield self._review(run, task, "critic", prompt, tree, names, [])

    def _review_rules(self) -> dict:
        return {"craft": context.own(self.config, "reviewer"), "most": self.config["limits"]["max_diff_chars"]}

    def _pack_reviews(self, run: dict, task: dict | None, tree: Path, packs: list, results: list[dict]):
        if self.config["critic"]["mode"] == "off":
            return
        said: list[str] = []
        for pack, spec in [(p, s) for p in packs for s in p.gates if s["stage"] == "llm"]:
            source = next((r for r in results if r["gate"] == spec.get("images_from")), None)
            images = [p for p in (source or {}).get("evidence_paths", []) if Path(p).is_file() and fnmatch(Path(p).name, spec.get("images", "*"))]
            if source is not None and not images:
                yield gate.result(spec["id"], "SKIPPED", skip_reason="no hay capturas")
                continue
            design = next((tree / f for f in pack.protected if (tree / f).is_file()), None)
            rubric = "\n\n".join((pack.path / f).read_text(encoding="utf-8") for f in (spec["rubric"], *spec.get("attach", [])))
            if spec.get("witness"):
                res = self._review(run, task, spec["id"], review.witness_prompt(rubric), tree, [], images)
                said.append(res["summary"])
                yield {**res, "verdict": "PASS", "issues": []} if res["verdict"] == "FAIL" else res
                continue
            prompt = review.blind_prompt(rubric, run["goal"], said) if spec.get("blind") else review.visual_prompt(
                rubric, run["goal"], design.read_text(encoding="utf-8") if design else "", (source or {}).get("summary", ""))
            yield self._review(run, task, spec["id"], prompt, tree, [], images)

    def _my_stop(self) -> threading.Event | None:
        """The order to stop of the check, merge or final review that this thread is doing. A direction looks at its own."""
        return next((j.stop for k, j in list(self.jobs.items()) if j.thread is threading.current_thread() and k.startswith(("task:", "final:"))), None)

    def _review(self, run: dict, task: dict | None, name: str, prompt: str, tree: Path, files: list[str], images: list[str]) -> dict:
        if task:
            self.store.update("tasks", task["id"], step=f"revisión {name}", step_at=time.time())
        # A second opinion is worth more from another vendor than the one that wrote most of the change.
        writers = Counter(t["tool"] for t in self.store.all(
            "SELECT tool FROM turns WHERE run_id=? AND kind='worker' AND (? IS NULL OR task_id=?)",
            run["id"], task and task["id"], task and task["id"]))
        author = writers.most_common(1)[0][0] if writers else None
        stop = self._my_stop()
        logs = self._logs(run["id"], task["key"] if task else "final")
        with review.workspace(tree, files) as folder:
            copies = []
            for n, image in enumerate(images):  # Some CLIs only open files inside their own folder.
                copy = folder / f"screenshot-{n + 1}{Path(image).suffix}"
                copy.write_bytes(Path(image).read_bytes())
                copies.append(str(copy))
            result, problem = self._ask_model(run["id"], task["id"] if task else None, "review", lambda r: invoke.Turn(
                prompt, folder, model=r.model, effort=r.effort, schema="review", permission="read_only", images=copies,
                timeout_s=600, log_path=logs / f"{int(time.time())}_{io.slugify(name)}.log"), avoid_tool=author, insist=review.INSIST, stop=stop)
        if stop and stop.is_set() and (result is None or result.error_kind == "interrupted"):
            raise Stopped
        if result is None or not result.ok:
            return gate.result(name, "ESCALATE", f"No hubo revisión: {problem}")
        return review.to_gate(name, result.data, duration_s=result.duration_s, cost_usd=0.0)

    def _gate_failed(self, task: dict, res: dict, *, looks: int = 0) -> None:
        """Send the failure back to the same worker, with a stronger model, until it stops making progress.
        `looks`: reviews so far. They have their own limit and are not failed attempts."""
        text, limits = gate.render(res), self.config["limits"]
        rules = {i["rule"] for i in res["issues"]}
        if res["verdict"] == "ABORT":
            with self.store.tx():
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
    def _done(self, task: dict) -> bool:
        if done := self._set(task, status="done", reason="", step="", failure="", note=""):
            self.store.event("done", f"{task['key']} terminada. {task['summary']}", task["run_id"], task["id"])
        return done

    def _integrate(self, task_id: str) -> None:
        """Merge into the run's branch, prove that everything still works together, or undo it."""
        task = self.store.task(task_id)
        if not self._set(task, status="integrating", step="integrando", step_at=time.time()):
            return
        stop = self._my_stop()
        with self.merge_lock:
            run = self.store.run(task["run_id"])
            tree, own = self._integration(run), Path(task["worktree"])
            before = git.head(tree)
            self._set(task, step="integrando")  # It may have waited long for its turn: not if another supervisor is at it.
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
                try:
                    error = commands.setup(tree, self.config["verify"], logs, stop=stop)
                    res = gate.result("integration", "FAIL", error, issues=[gate.issue("setup.failed", error[:300])]) if error else \
                        commands.verify(cmds, tree, self.config["verify"], logs, limits=self.config["context"], name="integration", stop=stop)
                except Stopped:
                    if self._set(task, status="approved", step="") or not self.lost:  # Lost, the folder belongs to another supervisor.
                        git.run(tree, "reset", "--hard", "-q", before)
                    return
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
            with self.store.tx():
                if done := self._done(task):
                    self.store.meta(f"good:{run['id']}", tip)
                    self.store.meta(f"merged:{task_id}", "1")
                    self.store.update("tasks", task_id, base_sha=task["head_sha"])
            if not done and not self.lost:  # Cancelled meanwhile: its work must not be delivered.
                git.run(tree, "reset", "--hard", "-q", before)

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
        if stat and not run["reviewed"] and self.config["critic"]["mode"] == "final" and not sizes.is_small(self.store, run_id):
            past = json.loads(self.store.meta(f"final:{run_id}") or '{"looks": 0, "tree": "", "summary": ""}')
            now = git.out(tree, "rev-parse", "HEAD^{tree}").strip()
            if past["tree"] == now:  # The authors insist on their work: another look would say the same.
                self.store.update("runs", run_id, reviewed=1)
                verdict = f"\nLa revisión pedía esto, y sus autores han decidido dejarlo como está: {past['summary']}"
            elif sum(_changed_lines(tree, run["base_sha"])) < SMALL_DIFF:
                self.store.update("runs", run_id, reviewed=1)
            else:
                self.store.event("review", "Revisión final del conjunto" + (", otra vez tras las correcciones" if past["looks"] else ""), run_id)
                prompt, names = review.code_prompt(tree, run["base_sha"], run["goal"], [a for t in done for a in t["acceptance"]] + self.store.interfaces(run_id) + lessons.lines(self.store),
                                                   notes=[t["summary"] for t in done],
                                                   guides=[g for p in self.packs if any(p.applies(t) for t in done) or p.applies({}, git.changed_files(tree, run["base_sha"]))
                                                           for g in p.code_guides], **self._review_rules())
                res = self._review(run, None, "critic", prompt, tree, names, [])
                self.store.insert("gates", ts=time.time(), run_id=run_id, task_id=None, gate="critic", verdict=res["verdict"], result=res)
                self.store.event("gate", f"revisión final: {res['verdict']} · {res['summary']}", run_id)
                if self.store.run(run_id)["status"] != "running":
                    return
                looks = past["looks"] + 1
                self.store.meta(f"final:{run_id}", json.dumps({"looks": looks, "tree": now, "summary": res["summary"]}))
                if res["verdict"] == "FAIL" and looks <= self._rounds(run_id):
                    self._fix(run, "revision", "Corregir lo que encontró la revisión final", sender="reviewer", issues=res["issues"],
                              what="An independent review of the finished work found this. Fix what is right. If a finding is wrong, "
                                   "leave the code as it is and say why in summary.")
                    return
                self.store.update("runs", run_id, reviewed=1)
                verdict = f"\nRevisión independiente: {res['summary']}"
                if res["verdict"] == "FAIL":
                    verdict += "\nNo quedan vueltas y aún pide:\n" + "\n".join(gate.issue_line(i) for i in res["issues"])
        if self.store.run(run_id)["status"] != "running":
            return  # The person stopped it during the checks.
        missing = [t for t in tasks if t["status"] != "done" and t["reason"] != DROPPED]
        lines = [f"- {t['key']}: {t['summary']}" for t in done] + [f"- {t['key']}: SIN TERMINAR. {t['reason']}" for t in missing]
        summary = "\n".join(lines) + (f"\n{stat}" if stat else "\nSin cambios en los archivos.") + verdict + self._effort(run)
        self.store.update("runs", run_id, summary=summary)
        if not missing:
            effort.finish(self.store, run_id)
        if not stat:
            self._close_run(run, "done", summary)
        else:
            self._ask_merge(self.store.run(run_id))

    def _effort(self, run: dict) -> str:
        """How long it took and how many times it went back, for who asked for it."""
        turns = self.store.one("SELECT COUNT(*) n, SUM(kind='worker') w FROM turns WHERE run_id=?", run["id"])
        extra = (turns["w"] or 0) - len([t for t in self.store.tasks(run["id"]) if t["started_at"]])
        minutes = (time.time() - run["created_at"]) / 60
        return (f"\nHa tardado {minutes:.0f} min" if minutes >= 1 else "\nHa tardado menos de un minuto") + f", con {turns['n']} turnos de modelo" + (
            f" y {extra} correcciones." if extra > 1 else " y una corrección." if extra == 1 else ", a la primera.")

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
            self.store.event("review", f"Comprobando el resultado completo: {pack.manifest['title'].lower()}", run["id"])
            logs = self._logs(run["id"], "final")
            whole = {"key": "final", "title": run["title"], "what": run["goal"], "packs": [pack.id], "preview": preview}
            values, results = gates.pack_values(whole, changed, logs), []
            stop = self._my_stop()
            try:
                commands.setup(tree, self.config["verify"], logs, stop=stop)
                for spec in specs:
                    results.append(gate.waive(pack.run_gate(spec, tree, values, stop), sizes.ignored(self.store, run["id"])))
                if not sizes.is_small(self.store, run["id"]):
                    results += [r for r in self._pack_reviews(run, None, tree, [pack], results) if r]
            finally:
                git.run(tree, "clean", "-fdq")
            self.store.meta(f"whole:{run['id']}:{pack.id}", str(rounds + 1))  # Cut off by a pause, it does not count.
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
        with self.store.tx():
            if self.store.run(run["id"])["status"] not in ("running", "review"):
                return  # The person paused or cancelled it meanwhile.
            self.store.update("runs", run["id"], status="review")
            mail.ask_human(self.store, run_id=run["id"], kind="merge", options=["fusionar", "ahora no"], text=(
                (problem + "\n\n" if problem else "") + f"Trabajo listo en la rama {run['branch']}.\n{run['summary']}\n"
                f"Fusiona en {run['base_branch']} o escribe qué cambiarías."))

    def _close_run(self, run: dict, status: str, summary: str) -> None:
        self._stop_jobs(lambda key: key.startswith("task:"), "cancel")
        close_run(self.store, run, status, summary)


def _why_waiting(exc: BaseException) -> str:
    return ("Sin espacio en el disco: el trabajo espera y sigue solo en cuanto lo haya" if db.no_room(exc) else
            "Otro programa tiene ocupados los datos de Flock: el trabajo espera y sigue solo en cuanto los suelte")


def _room(root: Path) -> bool:
    """Whether there is some space wherever Flock and its agents write."""
    try:
        return all(shutil.disk_usage(p).free > ROOM for p in (root, paths.user_home(), tempfile.gettempdir()))
    except OSError:
        return True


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
        run = store.run(run["id"])  # As it is now: another process may have closed it.
        if status != "merged" and run["status"] not in (*ACTIVE_RUN, "queued"):
            return
        if status == "cancelled":  # What `reopen` needs to undo it.
            store.meta(f"before:{run['id']}", json.dumps({
                "status": store.meta(f"paused:{run['id']}") if run["status"] == "paused" else run["status"],
                "tasks": {t["id"]: t["status"] for t in store.tasks(run["id"])}, "questions": [q["id"] for q in mail.open_questions(store, run["id"]) if q["run_id"] and q["kind"] != lessons.KIND]}))
        store.update("runs", run["id"], status=status, summary=summary, finished_at=time.time())
        mail.cancel_questions(store, run["id"], alerts=True)
        for t in store.tasks(run["id"]):
            if t["status"] not in CLOSED:
                store.update("tasks", t["id"], status="cancelled")
        store.event("run", f"{ {'merged': 'Fusionado', 'cancelled': 'Cancelado', 'failed': 'No se pudo terminar', 'done': 'Terminado'}.get(status, status)}. {summary}", run["id"])
    lessons.note(store, run["id"])


def reopen_run(store: Store, root: Path, run: dict) -> None:
    """Undo a cancellation: the job goes on from where it was, if its branches are still there."""
    before = json.loads(store.meta(f"before:{run['id']}") or "{}")
    if not before:
        raise ValueError("Ese trabajo no se puede reabrir")
    lost = [b for b in [run["branch"] if run["worktree"] else None, *(t["branch"] for t in store.tasks(run["id"]))]
            if b and not git.ok(root, "rev-parse", "-q", "--verify", f"refs/heads/{b}")]
    if lost:
        raise ValueError(f"No se puede reabrir: ya no existe la rama {lost[0]}")
    with store.tx():
        if store.active_run():
            raise ValueError("Hay otro trabajo abierto. Cuando acabe, repite")
        store.update("runs", run["id"], status=before["status"], summary=None, finished_at=None)
        for task_id, status in before["tasks"].items():
            store.update("tasks", task_id, status=status)
        questions = before["questions"]
        # What was answered right before still has to be asked if that answer closed the job, or if it was to merge.
        for kind in [{"awaiting_plan": "plan", "review": "merge"}.get(before["status"])]:
            questions += [q["id"] for q in store.all("SELECT id FROM messages WHERE run_id=? AND type='question' AND (kind=? OR kind=? AND kind='merge') "
                                                     "ORDER BY created_at DESC LIMIT 1", run["id"], f"{kind}/handled", kind)]
        for task_id in [t for t, status in before["tasks"].items() if status == "waiting_human"]:
            questions += [q["id"] for q in store.all("SELECT * FROM messages WHERE task_id=? AND type='question' ORDER BY created_at DESC LIMIT 1", task_id)
                          if q["kind"].endswith("/handled")]
        for question in dict.fromkeys(questions):
            store.execute("UPDATE messages SET closed_at=NULL, delivered_at=NULL, answer=NULL, kind=REPLACE(kind, '/handled', '') WHERE id=?", question)
        store.event("run", "Trabajo reabierto donde estaba", run["id"])


def start_next(store: Store, root: Path) -> bool:
    """Open the first job of the queue, on top of what its branch has now. False if there is none."""
    while waiting := store.queue():
        run = waiting[0]
        base = git.run(root, "rev-parse", "-q", "--verify", f"refs/heads/{run['base_branch']}", check=False).stdout.strip()
        if not base:
            close_run(store, run, "failed", f"Ya no existe la rama {run['base_branch']}")
            continue
        minutes = float(store.meta(f"minutes:{run['id']}") or 0)
        with store.tx():
            if store.active_run():
                return True
            if store.run(run["id"])["status"] != "queued":
                continue  # Taken out of the queue just now.
            store.update("runs", run["id"], status=store.meta(f"first:{run['id']}") or "planning", base_sha=base, created_at=time.time())
            store.meta(f"deadline:{run['id']}", str(time.time() + minutes * 60 if minutes else 0))
            store.event("run", f"Empieza el siguiente de la cola: {run['title']}", run["id"])
        return True
    return False


def merge_run(store: Store, root: Path, run: dict) -> str:
    """The only place that writes to the user's branch, and only when a person asks for it."""
    current = git.out(root, "rev-parse", "--abbrev-ref", "HEAD")
    if current != run["base_branch"]:
        raise ValueError(f"Estás en la rama {current}. Cambia a {run['base_branch']} y repite: flk merge")
    if git.ok(root, "rev-parse", "-q", "--verify", "MERGE_HEAD"):  # Ours would fail, and undoing it would undo theirs.
        raise ValueError("Tienes otra fusión a medias en esta carpeta. Termínala con git commit, o déjala con git merge --abort, y repite: flk merge")
    dirty = set(git.changed_files(root, "HEAD"))
    touched = set(git.out(root, "diff", "--name-only", f"{run['base_sha']}...{run['branch']}").splitlines())
    if clash := sorted(dirty & touched):
        raise ValueError(f"Tienes cambios sin guardar en archivos que se van a fusionar: {', '.join(clash[:5])}")
    tip = git.out(root, "rev-parse", run["branch"])
    files = worktrees.merge(root, run["branch"], f"{io.clip(run['title'] or 'Flock', 72)}\n\nFlock-Run: {run['id']}")
    if files:
        raise ValueError(f"Conflicto con cambios nuevos en {run['base_branch']}: {', '.join(files[:5])}. No se ha cambiado nada")
    sha = git.head(root)
    store.meta(f"tip:{run['id']}", tip)  # Its branch goes away, but this commit stays in the history of the merge.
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
