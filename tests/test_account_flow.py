"""Accounts that run out, are signed out or come back in the middle of a job. Fake agents, real processes."""
from __future__ import annotations

import contextlib
import io as stdio
import json
import os
import time
import unittest
from unittest import mock

from flock import cli
from flock.adapters import registry
from flock.budget import probes
from flock.common import config, paths
from flock.control import engine, mail
from flock.setup import detect, doctor
from tests.helpers import TeamTest, plan, reply, task

OUT = "HTTP 429: rate limit, try again in 2h"
LOGIN = "Not logged in. Please log in"
OK = {"verdict": "PASS", "summary": "Bien", "issues": []}


class AccountTest(TeamTest):
    def turns(self, kind: str = "worker") -> list[tuple[str, str]]:
        return [(t["account"], t["outcome"]) for t in self.store.all("SELECT account, outcome FROM turns WHERE kind=? ORDER BY id", kind)]

    def api(self) -> None:
        for account in self.session.config["accounts"].values():
            account["billing"] = "api"
        self.session.config["pricing"]["mock"] = {"input_per_1m": 1e4, "cached_per_1m": 1e4, "output_per_1m": 1e4}

    def later(self, seconds: float) -> None:
        """Both accounts are used up for a moment."""
        self.eng_quota = self.idle_engine().quota
        for name in self.accounts:
            self.eng_quota.trip(name, "default", "429", seconds)


class SignedInAgain(AccountTest):
    """One account is signed out and the other is used up for two hours."""

    def wait_without_accounts(self):
        self.agents({"match": "Task: a", "times": 1, "fail": LOGIN}, {"match": "Task: a", "times": 1, "fail": OUT},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.wait(lambda: self.store.find_task(self.store.last_run()["id"], "a")["wake_at"] > time.time() + 60, what="the task to wait")
        return eng

    def soon(self) -> None:
        """The task looks at its accounts every five minutes. Not in a test."""
        self.store.execute("UPDATE tasks SET wake_at=0")

    def test_flk_accounts_login_brings_it_back(self):
        eng = self.wait_without_accounts()
        with mock.patch.object(detect, "sign_in", return_value=""), contextlib.redirect_stdout(stdio.StringIO()):
            self.assertEqual(cli.main(["accounts", "login", "uno"]), 0)
        self.wait(lambda: not eng.broken, timeout=10, what="the account to come back")
        self.soon()
        self.question("merge")
        self.assertEqual(self.turns(), [("uno", "auth"), ("dos", "quota"), ("uno", "none")])

    def test_signing_in_with_the_tool_itself_brings_it_back(self):
        signed = self.tmp / "signed"
        check = ["-c", f"import os, sys; sys.exit(not os.path.exists({str(signed)!r}))"]
        with mock.patch.dict(registry.get("mock"), login_status_args=check):
            eng = self.wait_without_accounts()
            eng._quota_job(0)
            self.assertIn("uno", eng.broken, "nobody has signed in")
            signed.touch()
            eng._quota_job(0)
        self.assertFalse(eng.broken)
        self.soon()
        self.question("merge")

    def test_one_that_says_it_is_signed_in_and_is_not_is_not_tried_for_ever(self):
        with mock.patch.dict(registry.get("mock"), login_status_args=["-c", ""]):
            eng = self.wait_without_accounts()
            eng._quota_job(0)
        self.assertIn("uno", eng.broken)


class NobodySignedIn(AccountTest):
    accounts = {"uno": {"tool": "mock"}}

    def test_a_plan_says_what_to_do(self):
        self.agents({"match": ".", "fail": LOGIN})
        run_id = self.session.start("algo")
        self.start_engine()
        self.wait(lambda: self.store.run(run_id)["status"] == "failed")
        self.assertIn("flk accounts login uno", self.store.run(run_id)["summary"])

    def test_the_question_of_a_task_says_what_to_do(self):
        self.agents({"match": ".", "fail": LOGIN})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("flk accounts login uno", self.question("stalled")["text"])


class NothingLeft(AccountTest):
    """Tasks wait for the quota. So does everything else that a model does."""

    def test_a_plan_waits(self):
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.later(8)
        self.session.start("algo", level="L2")
        self.start_engine()
        self.question("merge")

    def test_a_plan_waits_for_an_account_that_others_are_using(self):
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        quota = self.idle_engine().quota
        slots = [quota.acquire(name, 2, "otro") for name in ("uno", "uno", "dos", "dos")]
        self.session.start("algo", level="L2")
        self.start_engine()
        time.sleep(16)
        self.assertEqual(self.store.last_run()["status"], "planning")
        for slot in slots:
            quota.release(slot)
        self.question("merge")

    def test_the_person_knows_until_when_and_can_stop_it(self):
        self.later(7200)
        self.session.start("algo")
        self.start_engine()
        self.wait(lambda: any("espera cuota hasta" in e for e in self.events("quota")), timeout=10, what="the reason")
        self.session.stop()
        self.wait(lambda: not self.store.supervisor_alive(), timeout=15, what="the supervisor to end")


class Outage(AccountTest):
    def test_a_task_goes_to_another_account_when_one_does_not_answer(self):
        self.agents({"match": "Task: a", "times": 2, "fail": "NOT_FOUND (code 404)"}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        for n in (1, 2):
            self.wait(lambda: len(self.turns()) == n and self.status("a") == "ready")
            self.store.execute("UPDATE tasks SET wake_at=0")
        self.question("merge")
        self.assertEqual([a for a, _ in self.turns()], ["uno", "uno", "dos"])


class OutageAlone(AccountTest):
    accounts = {"uno": {"tool": "mock"}}

    def test_the_only_account_is_tried_again(self):
        self.agents({"match": "Task: a", "times": 2, "fail": "NOT_FOUND (code 404)"}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        for n in (1, 2):
            self.wait(lambda: len(self.turns()) == n and self.status("a") == "ready")
            self.store.execute("UPDATE tasks SET wake_at=0")
        self.question("merge")


class ServiceDown(AccountTest):
    """docs of the vendors call it 529, 503 or a lost connection. It is not the fault of the agent."""
    DOWN = "API Error: 529 Overloaded"

    def setUp(self):
        super().setUp()
        for name, value in (("OUTAGE_S", (0.3, 1)),):
            patch = mock.patch.object(engine, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_task_spends_no_attempts_and_goes_on(self):
        self.agents({"match": "Task: a", "times": 6, "fail": self.DOWN}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertEqual(len(self.turns()), 7)
        self.assertEqual({a for a, _ in self.turns()}, {"uno", "dos"}, "the other account is tried too")
        self.assertEqual(self.store.find_task(self.store.last_run()["id"], "a")["attempt"], 0)

    def test_after_an_hour_the_person_decides(self):
        self.agents({"match": "Task: a", "fail": self.DOWN})
        self.session.start("x", plan=plan(task("a")))
        with mock.patch.object(engine, "OUTAGE_ASK_S", 1):
            self.start_engine()
            self.assertIn("una hora", self.question("stalled")["text"])

    def test_a_plan_waits_for_it(self):
        self.agents({"match": "Goal:", "times": 9, "fail": self.DOWN}, {"match": "Goal:", "reply": plan(task("a"))},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("algo", level="L2")
        self.start_engine()
        self.question("merge")

    def test_a_message_that_it_did_not_read_arrives_later(self):
        self.agents({"match": "Task: a", "times": 1, "fail": self.DOWN}, {"match": "léeme", "write": {"a.txt": "1"}, "reply": reply()},
                    {"match": "Task: a", "reply": reply()})
        run_id = self.session.start("x", plan=plan(task("a")))
        run_id = run_id["id"] if isinstance(run_id, dict) else run_id
        mail.send(self.store, run_id=run_id, sender="human", to="a", type="request", text="léeme")
        self.start_engine()
        self.question("merge")
        self.assertEqual(len(self.turns()), 2)


class Words(AccountTest):
    def test_a_limit_that_ends_another_day_says_which(self):
        self.agents({"match": "Task: a", "times": 1, "fail": OUT}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        until = time.time() + 3 * 86400
        with mock.patch("flock.budget.quota.Quota.trip", return_value=until):
            self.start_engine()
            self.question("merge")
        self.assertIn(time.strftime("%d/%m", time.localtime(until)), self.events("quota")[0])

    def warnings(self, *resets: float | None) -> int:
        eng = self.idle_engine()
        with mock.patch.object(probes, "refresh", return_value={}):
            for at in resets:
                eng.quota.record_windows("uno", [{"pool": "default", "window": "5h", "used_pct": 95, "resets_at": at}])
                eng._quota_job(300)
        return len(self.events("quota"))

    def test_a_limit_is_announced_once(self):
        now = time.time()
        self.assertEqual(self.warnings(now + 3600, now + 3601, now + 3599), 1)

    def test_the_next_limit_is_announced_too(self):
        self.store.meta("warned:uno:default:5h", str(time.time() - 60))
        self.assertEqual(self.warnings(time.time() + 3600), 1)


class RemovedAccount(AccountTest):
    def test_a_task_that_was_given_to_it_asks(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "write": {"b.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a"), task("b", after=["a"])))
        self.session.change_task("b", route="dos/mock")
        data = config.load()
        del data["accounts"]["dos"]
        data["work"]["general"]["normal"] = ["uno/mock"]
        config.save(paths.user_config(), {k: data[k] for k in ("accounts", "work", "critic")})
        self.session.watch.refresh()
        self.start_engine()
        self.assertIn("dos", self.question("stalled")["text"])
        self.assertTrue(self.store.supervisor_alive())


class AtTheSameTime(AccountTest):
    def test_a_turn_that_ends_well_does_not_reopen_an_account_that_ran_out_meanwhile(self):
        self.agents({"match": "Task: a", "sleep": 3, "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "times": 1, "sleep": 1, "fail": OUT},
                    {"match": "Task: b", "write": {"b.txt": "1"}, "reply": reply()}, {"match": "Task: c", "write": {"c.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"]), task("c", scope=["c.txt"], after=["a"])))
        self.start_engine()
        self.question("merge")
        used = {t["key"]: t["account"] for t in self.store.all("SELECT key, account FROM tasks")}
        self.assertEqual(used, {"a": "uno", "b": "dos", "c": "dos"})


class Doctor(AccountTest):
    accounts = {"uno": {"tool": "mock"}}

    def test_an_account_that_is_signed_out_is_not_fine(self):
        """Claude Code 2 answers /usage without a session, only with no limits in it."""
        out = stdio.StringIO()
        with mock.patch.dict(registry.get("mock"), login_status_args=["-c", "raise SystemExit(1)"]), contextlib.redirect_stdout(out):
            code = doctor.run(self.repo)
        self.assertIn("flk accounts login uno", out.getvalue())
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
