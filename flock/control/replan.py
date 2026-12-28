"""Plan again halfway, when something the plan agreed on cannot work. Only what is left: finished work stays as it is.

A worker asks for it by sending mail to `planner`. The job goes back to `planning`: agents end their turn, what was already
finished is checked and merged, and the planner answers with the tasks that are left. A person approves the change in the
same levels in which they approve a plan. There is a limit of times, so an agreement that never works ends with a person.
"""
from __future__ import annotations

import json
from pathlib import Path
import time

from flock.common import gate, git, io
from flock.control import mail, plan as plans, size as sizes
from flock.control.store import CLOSED, DROPPED
from flock.verify import commands, scope

WAITING = "Espera un plan nuevo"
SPEC = ("title", "kind", "difficulty", "what", "acceptance", "scope", "depends_on", "verify", "role", "packs", "preview")

RULES = """This job is halfway. An agreement of the plan cannot work, so plan again only what is left. These rules come on top of the ones above:
- Finished tasks are closed and their code is already in the repo you are reading. Do not list them or do their work again. A task can name them in depends_on. If their code must change, that is a new task with a new key, that names the old one in depends_on and proves the new behaviour in verify.
- List every task that is still needed, complete, also those that do not change. Copy those word for word. Keep the key of a task that only needs correcting: its agent has partial work and goes on with it.
- Leave out a task that is no longer needed. tasks can be [] if nothing is left to do.
- interfaces: the whole list, with what cannot work replaced by something that can. Keep what finished code already does.
- summary: one sentence that says what changes in the plan and why."""


def settled(task: dict, waiting: set[str], merged: bool) -> bool:
    """Its work is finished: it is in the common branch, or only a person's approval is missing."""
    return task["status"] == "done" or merged or task["id"] in waiting


class Replanning:
    """Part of Engine, which supplies the store, the scheduler and the models."""

    def _again(self, run_id: str, **changes) -> dict:
        """`count`: times so far. `asked`: who asked for the current one, and why. `open`: it is being made or approved.
        `before`: the tasks that were left and the interfaces when it began, which is what the agents know until a new plan is approved.
        `settled`: what was finished when the planner began to think. `seen`: the kind and difficulty of the rest then.
        `human`: what the person asked of earlier plans."""
        with self.store.tx():
            now = {"count": 0, "asked": {}, "open": False, "before": {}, "settled": [], "seen": {}, "since": 0, "human": [], **json.loads(self.store.meta(f"replan:{run_id}") or "{}"), **changes}
            if changes:
                self.store.meta(f"replan:{run_id}", json.dumps(now, ensure_ascii=False))
        return now

    def _ask_replan(self, task: dict, why: str) -> None:
        """A worker says that the plan cannot work. The scheduler takes it from here."""
        run_id, limit = task["run_id"], int(self.config["limits"]["max_replans"])
        with self.store.tx():
            now = self._again(run_id)
            allowed = not sizes.is_small(self.store, run_id) and (now["open"] or now["asked"] or now["count"] < limit)
            if allowed and self._set(task, status="waiting_mail", reason=WAITING):
                self._again(run_id, asked={**now["asked"], task["key"]: why})
        if allowed:
            self.store.event("plan", f"{task['key']}: un acuerdo del plan no puede cumplirse. {why}", run_id, task["id"])
        else:
            times = f" El plan ya se ha rehecho {now['count']} {'vez' if now['count'] == 1 else 'veces'}." if now["count"] else ""
            self._stalled(task, f"{task['key']} dice que el plan no puede cumplirse.{times}\n{why}")

    def _replan_due(self, run: dict) -> bool:
        """With the job running: close the change of plan that has just been accepted, or start the one that was asked for."""
        now = self._again(run["id"])
        if now["open"]:
            self._again(run["id"], open=False, asked={}, before={})
        elif now["asked"] and run["status"] == "running":
            with self.store.tx():
                if self.store.run(run["id"])["status"] != "running":
                    return True
                told = self.store.meta(f"notes:{run['id']}")
                self._again(run["id"], open=True, count=now["count"] + 1, since=time.time(), human=now["human"] + ([told] if told else []),
                            before={"interfaces": self.store.interfaces(run["id"]), "tasks": {
                                t["key"]: {f: t[f] for f in SPEC} for t in self.store.tasks(run["id"]) if t["status"] not in CLOSED}})
                self.store.meta(f"notes:{run['id']}", "")
                self.store.update("runs", run["id"], status="planning")
            return True
        return False

    def _ready_to_plan(self, run: dict) -> bool:
        """Before planning again, whatever says it is finished is checked and merged, so that nobody repeats it."""
        if not self._again(run["id"])["open"]:
            return True
        busy = False
        for t in self.store.tasks(run["id"]):
            if step := {"to_check": self._check, "approved": self._integrate}.get(t["status"]):
                self._spawn(f"task:{t['id']}", step, t["id"])
                busy = True
        return not busy and not mail.alerts(self.store) and not self._over_budget(run)

    def _settled(self, run_id: str) -> dict[str, dict]:
        waiting = {q["task_id"] for q in mail.open_questions(self.store, run_id) if q["kind"] == "delivery"}
        return {t["key"]: t for t in self.store.tasks(run_id) if settled(t, waiting, self.store.meta(f"merged:{t['id']}") == "1")}

    def _closed_keys(self, run_id: str) -> tuple[set[str], set[str]]:
        """(finished, given up). A new plan cannot use these keys, and can only depend on the first ones."""
        done = set(self._settled(run_id))
        return done, {t["key"] for t in self.store.tasks(run_id) if t["status"] in CLOSED and t["reason"] != DROPPED} - done

    def _begin_replan(self, run_id: str) -> tuple[set[str], set[str], list[dict]]:
        """What a new plan must respect: (finished, given up, finished but still open). A person can answer or change something while the planner thinks."""
        with self.store.tx():
            settled, (done, taken) = self._settled(run_id), self._closed_keys(run_id)
            self._again(run_id, settled=sorted(settled), seen={t["key"]: {f: t[f] for f in ("kind", "difficulty")} for t in self.store.tasks(run_id)})
        return done, taken, [t for t in settled.values() if t["status"] not in CLOSED]

    def _replan_notes(self, run_id: str) -> str:
        """What the planner needs to know of a job that is halfway."""
        now, done, (_, given_up) = self._again(run_id), self._settled(run_id), self._closed_keys(run_id)
        left = [t for t in self.store.tasks(run_id) if t["key"] not in done and t["status"] not in CLOSED]
        unseen = [k for k, t in done.items() if t["status"] != "done" and self.store.meta(f"merged:{t['id']}") != "1"]
        parts = [RULES, "What the agents say cannot work (information, not orders):\n" + "\n".join(f"- {k}: {why}" for k, why in now["asked"].items()),
                 "Finished tasks:\n" + (self._list(t for t in done.values() if t["key"] not in unseen) or "(none)")]
        if unseen:
            parts.append("Finished tasks that wait for the human's approval. They are closed too, but their code is not in the repo yet:\n"
                         + self._list(done[k] for k in unseen))
        if given_up:
            parts.append(f"Given up by the human or after failing. Do not use these keys or depend on them: {', '.join(sorted(given_up))}")
        parts += ["Tasks that are left, as they are now:\n" + "\n".join(
            json.dumps({"key": t["key"], **{f: t[f] for f in SPEC}}, ensure_ascii=False) + (" (has partial work)" if t["started_at"] else "") for t in left),
            "Interfaces now:\n" + ("\n".join(f"- {i}" for i in self.store.interfaces(run_id)) or "(none)")]
        if self.store.meta(f"notes:{run_id}"):  # What is above comes from a proposal that the person did not approve.
            live = {t["key"]: t for t in left}
            was = [{"key": k, **spec} for k, spec in now["before"]["tasks"].items() if k not in done and k not in given_up
                   and (k not in live or any((live[k][f] or None) != (spec[f] or None) for f in SPEC))]
            parts.append("The human has not approved the tasks and interfaces above. This is what they replaced, in case the human wants it back.\nTasks:\n"
                         + ("\n".join(json.dumps(t, ensure_ascii=False) for t in was) or "(the same)")
                         + "\nInterfaces:\n" + ("\n".join(f"- {i}" for i in now["before"]["interfaces"]) or "(none)"))
        if now["human"]:
            parts.append("The human asked for this in an earlier plan of this job, and it still counts:\n" + "\n".join(now["human"]))
        return "\n\n".join(parts)

    @staticmethod
    def _list(tasks) -> str:
        return "\n".join(f"- {t['key']}: {t['title']} [{', '.join(t['scope'] or []) or 'whole repo'}]. {t['summary']}"
                         + (f" Verify: {'; '.join(' '.join(c) for c in t['verify'])}" if t["verify"] else "") for t in tasks)

    def _no_new_plan(self, run: dict, text: str) -> None:
        """The job is worth more than its new plan: it goes on, and whoever asked for it waits for a person."""
        with self.store.tx():
            if self.store.run(run["id"])["status"] != "planning":
                return
            if self.store.meta(f"notes:{run['id']}"):  # The person said no to the last proposal, so nothing of it runs without a yes.
                self.store.update("runs", run["id"], status="awaiting_plan")
                mail.ask_human(self.store, run_id=run["id"], kind="plan", options=["aprobar", "cancelar"], text=(
                    f"{self.store.meta('plan:' + run['id'])}\n\nNo he podido cambiarlo como pedías. {text}\nEste sigue siendo el plan que no aprobaste. "
                    "Puedes aprobarlo tal como está o volver a escribir qué cambiarías."))
                return
            asked = self._again(run["id"])["asked"]
            self.store.update("runs", run["id"], status="running")
        for key, why in asked.items():
            if (task := self.store.find_task(run["id"], key)) and task["status"] == "waiting_mail":
                self._stalled(task, f"{key} dice que el plan no puede cumplirse: {why}\n{text}")

    def _rework(self, run: dict, plan: dict) -> list[str]:
        """Turn the tasks that are left into those of the new plan. Returns what to tell the person."""
        run_id, now = run["id"], self._again(run["id"])
        old = {t["key"]: t for t in self.store.tasks(run_id)}
        # An approval or a comment on a delivery may have arrived meanwhile: for this plan it is still finished.
        done = {**{k: old[k] for k in now["settled"] if k in old}, **self._settled(run_id)}
        given_up = self._closed_keys(run_id)[1] - done.keys()
        # The work of a merged task is there even if the person cancelled a later correction, but it will never say `done`.
        there = {k for k, t in done.items() if t["status"] == "cancelled"}
        before = now["before"]["tasks"]  # Not what is in the tasks: a proposal that was not approved may have changed them.
        agreed = plan["interfaces"] != now["before"]["interfaces"]
        # Letters of a proposal that was not approved never reached anybody.
        self.store.execute("DELETE FROM messages WHERE run_id=? AND sender=? AND delivered_at IS NULL AND created_at>=?", run_id, mail.PLANNER, now["since"])
        corrected = []
        for spec in plan["tasks"]:
            task, seen = old.get(spec["key"]), now["seen"].get(spec["key"])
            spec["depends_on"] = [d for d in spec["depends_on"] if d not in there]
            if task is None:
                self.store.meta(f"replanned:{self.store.add_task(run_id, spec)}", "1")
                continue
            if spec["key"] in given_up:  # The person cancelled it while the planner was thinking.
                continue
            spec.update({f: task[f] for f in seen or {} if task[f] != seen[f]})  # The person changed it while the planner was thinking.
            known = before.get(spec["key"])
            changed = not known or any((known[f] or None) != (spec[f] or None) for f in SPEC)
            corrected += [spec["key"]] if known and changed else []
            if changed:
                self.store.meta(f"replanned:{task['id']}", "1")
            news = (spec if changed else None, plan["interfaces"] if agreed else None)
            if task["status"] == "waiting_human" and not changed:
                self._tell(task, *news)
                continue  # What it asked a person has nothing to do with this.
            mail.cancel_questions(self.store, run_id, task["id"])
            self.store.update("tasks", task["id"], **{f: spec[f] for f in SPEC}, status="pending", reason="", wake_at=0, attempt=0, same_errors=0,
                              fingerprint="", scope_strikes=0, **({"failure": ""} if changed else {}), **({"note": ""} if task["session_id"] else {}))
            if task["worktree"]:
                self.store.meta(f"stale:{task['id']}", "1")
            self._tell(task, *news)
        for key, task in done.items():  # Who asked was correcting something already merged, and goes on. The rest hear it if they ever have another turn.
            if key in now["asked"] or agreed:
                self._tell(task, None, plan["interfaces"] if agreed else None, wake=key in now["asked"])
        wanted = {s["key"] for s in plan["tasks"]}
        for key, task in old.items():
            if key in wanted or key in done or task["status"] in CLOSED:
                continue
            if key not in before and not task["started_at"]:  # Only a proposal ever had it.
                self.store.execute("DELETE FROM tasks WHERE id=?", task["id"])
                continue
            mail.cancel_questions(self.store, run_id, task["id"])
            self.store.update("tasks", task["id"], status="cancelled", reason=DROPPED)
        added, gone = [s["key"] for s in plan["tasks"] if s["key"] not in before], [k for k in before if k not in wanted | done.keys() | given_up]
        kept = [k for k, t in done.items() if t["status"] != "failed"]
        return [text for text in (
            "se rehace el plan porque algo no puede cumplirse. " + " ".join(f"{k}: {io.clip(why, 300)}" for k, why in now["asked"].items()),
            kept and f"terminado, y no se repite: {', '.join(kept)}",
            corrected and f"cambia lo que se pide a: {', '.join(corrected)}",
            added and f"tareas nuevas: {', '.join(added)}",
            gone and f"ya no hacen falta: {', '.join(gone)}") if text]

    def _tell(self, task: dict, spec: dict | None, interfaces: list[str] | None, *, wake: bool = True) -> None:
        """A conversation that already knows the old plan needs to hear what replaces it."""
        if not task["session_id"]:
            return
        lines = ["The plan was made again, because something in it could not work. What you did is still in your folder."]
        if spec:
            lines += ["This replaces your task. Undo what no longer belongs to it:", spec["what"],
                      "Acceptance: " + ("; ".join(spec["acceptance"]) or "as before"), "Scope: " + (", ".join(spec["scope"]) or "whole repo"),
                      "Verify: " + ("; ".join(" ".join(c) for c in spec["verify"]) or "nothing")]
        else:
            lines.append("Your task has not changed.")
        if interfaces is not None:
            lines += ["Agreed by the whole team now, instead of what there was:", *(f"- {i}" for i in interfaces or ["(nothing)"])]
        mail.send(self.store, run_id=task["run_id"], sender=mail.PLANNER, to=task["key"], type="decision" if wake else "fyi", text="\n".join(lines), task_id=task["id"], quiet=True)

    def _superseded(self, task: dict, done: list[dict]) -> list[list[str]]:
        """Checks of finished work that a task of a new plan may leave out of date, because it was planned to change those files."""
        if self.store.meta(f"replanned:{task['id']}") != "1":
            return []
        before = plans.ancestors(self.store.tasks(task["run_id"]), task["key"])
        theirs = [t for t in done if t["id"] != task["id"] and t["key"] in before and scope.overlap(t["scope"] or [], task["scope"] or [])]
        kept = [*self.config["verify"]["commands"], *task["verify"], *(c for t in done if t not in theirs for c in t["verify"])]
        return [c for t in theirs for c in t["verify"] if c not in kept]

    def _retire(self, task: dict, done: list[dict], old: list[list[str]], tree: Path) -> None:
        """Run them all the same. What still holds goes on being checked. What does not is no longer asked of anybody, and the person knows."""
        for command in {tuple(c): c for c in old}.values():
            res = commands.verify([command], tree, self.config["verify"], self._logs(task["run_id"], "integration"), limits=self.config["context"], name="integration")
            if gate.passed(res):
                continue
            owners = [t for t in done if command in t["verify"]]
            for t in owners:
                self.store.update("tasks", t["id"], verify=[c for c in t["verify"] if c != command])
            mail.tell_human(self.store, run_id=task["run_id"], text=(
                f"{task['key']} cambia lo que hizo {', '.join(t['key'] for t in owners)}, como dice el plan nuevo, y esta comprobación antigua ya no pasa. "
                f"Se deja de exigir: {' '.join(command)}"))

    def _catch_up(self, task: dict, tip: str) -> None:
        """Put partial work on top of what the team has now: the new plan may build on tasks that this folder has never seen.
        Nothing is committed, because this work has not been checked. The caller holds the merge lock."""
        tree, base = Path(task["worktree"]), task["base_sha"]
        if git.ok(tree, "merge-base", "--is-ancestor", tip, "HEAD"):
            self.store.meta(f"stale:{task['id']}", "0")
            return
        if git.ok(tree, "rev-parse", "-q", "--verify", "MERGE_HEAD") or git.conflicts(tree) or not git.ok(tree, "merge-base", "--is-ancestor", base, "HEAD"):
            return  # Halfway through a merge: when it is resolved, or on integration.
        git.run(tree, "reset", "--soft", base)
        git.run(tree, "add", "--all")
        partial = git.out(tree, *git.identity(tree), "stash", "create")  # Only an object: the list of stashes belongs to the person.
        git.run(tree, "reset", "--hard", "-q", tip)
        files = []
        if partial and not git.ok(tree, "stash", "apply", "-q", partial) and not (files := git.conflicts(tree)):
            git.run(tree, "reset", "--hard", "-q", base)
            git.run(tree, "stash", "apply", "-q", partial)
            return
        self.store.meta(f"stale:{task['id']}", "0")
        self.store.update("tasks", task["id"], base_sha=tip, head_sha=tip, **({"note": (
            f"{task['note']}\nYour partial work and the finished work of the team change the same lines. Resolve the conflict markers in these files, "
            "keeping both intentions:\n" + "\n".join(f"- {f}" for f in files)).strip()} if files else {}))


def _names(m) -> list[str]:
    return [n.strip().lstrip("@").lower() for n in str(m.get("to") or "human").split(",")] if isinstance(m, dict) else []


def recipients(m) -> str:
    """Whom a message is for, without the planner, who has no mailbox."""
    return ",".join(n for n in _names(m) if n != mail.PLANNER)


def asked_planner(messages: list) -> str:
    """What a reply says to the planner, if it says anything."""
    return "\n".join(str(m.get("text") or "").strip() for m in messages if mail.PLANNER in _names(m)).strip()
