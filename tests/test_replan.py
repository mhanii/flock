"""Planning again halfway, when an agreement of the plan cannot work."""
from __future__ import annotations

from pathlib import Path
import unittest
from unittest import mock

from flock.adapters import invoke
from flock.common import git
from flock.control import mail, plan as plans, worktrees
from flock.control.store import DROPPED
from tests.helpers import TeamTest, plan, reply, task

OLD, NEW = "precio() -> str, en euros. Lo hace api", "precio() -> int, en céntimos. Lo hace api"
HALFWAY = "This job is halfway"


def agreed(what, *tasks, **more) -> dict:
    return {**plan(*tasks), "interfaces": [what], **more}


def ask(why="precio no puede ser str", status="waiting") -> dict:
    return reply(status, "no se puede", [{"to": "planner", "type": "request", "text": why}])


class Halted(TeamTest):
    def begin(self, what: dict, level="L2") -> str:
        run_id = self.session.start("una tienda", plan=what, level=level)
        self.engine = self.start_engine()
        return run_id

    def turns(self, key: str) -> int:
        run_id = self.store.last_run()["id"]
        return self.store.one("SELECT COUNT(*) n FROM turns WHERE task_id=? AND kind='worker'", self.store.find_task(run_id, key)["id"])["n"]

    def plans(self) -> int:
        return self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='plan'")["n"]


class Replan(Halted):
    def test_an_impossible_agreement_brings_a_new_plan_and_finished_work_is_not_repeated(self):
        self.agents(
            {"match": f"{HALFWAY}(?s:.*)api: precio no puede ser str(?s:.*)Finished tasks:\\n- base:(?s:.*)Interfaces now:\\n- precio\\(\\) -> str",
             "reply": agreed(NEW, task("api", scope=["api.py"], after=["base"], what="Return cents"), task("web", scope=["web.py"], after=["api"]),
                             summary="El precio pasa a céntimos")},
            {"match": "Task: base", "write": {"base.py": "b = 1\n"}, "reply": reply()},
            {"match": "Return cents(?s:.*)-> int", "write": {"api.py": "import base\nv = 1\n"}, "reply": reply()},
            {"match": "Task: api", "reply": ask()},
            {"match": "Task: web(?s:.*)-> int", "write": {"web.py": "import api\n"}, "reply": reply()})
        self.begin(agreed(OLD, task("base", scope=["base.py"]), task("api", scope=["api.py"], after=["base"]), task("web", scope=["web.py"], after=["api"]),
                          task("extra", scope=["extra.py"], after=["web"])), level="L1")
        shown = self.question("plan")["text"]
        for text in ("El precio pasa a céntimos", NEW, "precio no puede ser str", "no se repite: base", "cambia lo que se pide a: api", "ya no hacen falta: extra"):
            self.assertIn(text, shown)
        self.assertEqual(self.turns("web"), 0, "nobody goes on before the person approves the change")
        self.session.answer("ok")
        end = self.question("merge")["text"]
        self.assertNotIn("SIN TERMINAR", end)
        self.assertEqual((self.turns("base"), self.turns("api"), self.turns("web"), self.plans()), (1, 2, 1, 1))
        self.assertEqual(self.on_branch("web.py") + self.on_branch("base.py"), "import api\nb = 1\n")
        extra = self.store.find_task(self.store.last_run()["id"], "extra")
        self.assertEqual((extra["status"], extra["reason"]), ("cancelled", DROPPED))

    def test_it_goes_on_alone_where_the_person_does_not_approve_plans(self):
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api"))},
                    {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask(status="blocked")})
        self.begin(agreed(OLD, task("api")))
        self.question("merge")
        self.assertEqual(self.on_branch("api.txt"), "1")

    def test_there_is_a_limit_and_then_a_person_decides(self):
        self.agents({"match": HALFWAY, "reply": agreed(OLD, task("api"))}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("api")))
        self.assertIn("ya se ha rehecho 3 veces", self.question("stalled")["text"])
        self.assertEqual((self.plans(), self.turns("api")), (3, 4))

    def test_with_nobody_there_the_limit_ends_the_task_and_the_rest_is_delivered(self):
        self.session.config["limits"]["max_replans"] = 1
        self.agents({"match": HALFWAY, "reply": agreed(OLD, task("api", scope=["a"]), task("web", scope=["w.txt"]))},
                    {"match": "Task: api", "reply": ask()}, {"match": "Task: web", "sleep": 0.5, "write": {"w.txt": "1"}, "reply": reply()})
        self.begin(agreed(OLD, task("api", scope=["a"]), task("web", scope=["w.txt"])), level="L3")
        self.assertIn("api: SIN TERMINAR", self.question("merge")["text"])
        self.assertEqual((self.status("api"), self.plans(), self.on_branch("w.txt")), ("failed", 1, "1"))

    def test_zero_turns_it_off(self):
        self.session.config["limits"]["max_replans"] = 0
        self.agents({"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("api")))
        self.question("stalled")
        self.assertEqual(self.plans(), 0)

    def test_two_tasks_that_hit_the_same_agreement_share_one_plan(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)Finished tasks", "reply": agreed(NEW, task("api", scope=["api.txt"]), task("web", scope=["web.txt"]))},
                    *({"match": f"Task: {k}(?s:.*)-> int", "write": {f"{k}.txt": "1"}, "reply": reply()} for k in ("api", "web")),
                    {"match": "Task: (api|web)", "reply": ask()})
        self.begin(agreed(OLD, task("api", scope=["api.txt"]), task("web", scope=["web.txt"])))
        self.question("merge")
        self.assertLessEqual(self.plans(), 2, "one, or two if the second had not started yet")
        self.assertEqual(self.on_branch("api.txt") + self.on_branch("web.txt"), "11")

    def test_a_plan_that_repeats_finished_work_is_rejected(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)was rejected(?s:.*)closed(?s:.*)base", "reply": agreed(NEW, task("api", after=["base"]))},
                    {"match": HALFWAY, "reply": agreed(NEW, task("base"), task("api"))},
                    {"match": "Task: base", "write": {"base.txt": "1"}, "reply": reply()},
                    {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("base"), task("api", after=["base"])))
        self.question("merge")
        self.assertEqual((self.turns("base"), self.plans()), (1, 2))

    def test_the_person_can_correct_the_new_plan_and_it_counts_once(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)asked for these changes:\\nsin cache", "reply": agreed(NEW, task("api"))},
                    {"match": HALFWAY, "reply": agreed(NEW, task("api"), task("cache", after=["api"]))},
                    {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        run_id = self.begin(agreed(OLD, task("api")), level="L1")
        self.assertIn("tareas nuevas: cache", self.question("plan")["text"])
        self.session.answer("sin cache")
        self.wait(lambda: not self.store.find_task(run_id, "cache"), what="the rejected proposal to go")
        self.question("plan")
        self.session.answer("ok")
        self.question("merge")
        self.assertEqual(self.engine._again(run_id)["count"], 1)
        letters = [m for m in mail.delivered(self.store, run_id, "api") if m["sender"] == "planner"]
        self.assertEqual(len(letters), 1, "only what was approved reaches the agent")

    def test_without_a_new_plan_the_job_is_not_lost(self):
        self.agents({"match": HALFWAY, "reply": "no es un plan"}, {"match": "Task: base", "write": {"base.txt": "1"}, "reply": reply()},
                    {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("base"), task("api", after=["base"])))
        self.assertIn("precio no puede ser str", self.question("stalled")["text"])
        self.assertEqual((self.store.last_run()["status"], self.status("base")), ("running", "done"))
        self.session.answer("saltar")
        self.question("merge")

    def test_work_that_was_being_checked_is_finished_first(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)Finished tasks:\\n- web:", "reply": agreed(NEW, task("api", scope=["api.txt"]))},
                    {"match": "-> int", "write": {"api.txt": "1"}, "reply": reply()},
                    {"match": "Task: api", "sleep": 0.7, "reply": ask()}, {"match": "Task: web", "write": {"web.txt": "1"}, "reply": reply()})
        slow = [["python", "-c", "import time; time.sleep(2)"]]
        self.begin(agreed(OLD, task("api", scope=["api.txt"]), task("web", scope=["web.txt"], verify=slow)))
        self.question("merge")
        self.assertEqual((self.turns("web"), self.on_branch("web.txt")), (1, "1"))

    def test_partial_work_survives_a_restart_and_joins_what_was_finished(self):
        web = {"scope": ["web.txt", "web2.txt"]}
        both = [["python", "-c", "open('api.txt'), open('web.txt'), open('web2.txt')"]]
        self.agents({"match": HALFWAY, "times": 1, "sleep": 20, "reply": "tarde"},
                    {"match": HALFWAY, "reply": agreed(NEW, task("api", scope=["api.txt"]), task("web", **web, after=["api"], verify=both))},
                    {"match": "Task: api(?s:.*)-> int", "write": {"api.txt": "1"}, "reply": reply()},
                    {"match": "Task: api", "sleep": 1, "reply": ask()},
                    {"match": "Task: web(?s:.*)-> int", "write": {"web2.txt": "1"}, "reply": reply()},
                    {"match": "Task: web", "write": {"web.txt": "a medias"}, "sleep": 20, "reply": reply()})
        self.begin(agreed(OLD, task("api", scope=["api.txt"]), task("web", **web)))
        self.wait(self.script.with_name("script.json.0.0").exists, what="the planner at work")
        self.engine.end()
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("web.txt") + self.on_branch("web2.txt") + self.on_branch("api.txt"), "a medias11")

    def test_a_small_change_has_no_plan_to_make_again(self):
        self.agents({"match": "Task: a", "reply": ask()})
        self.session.start("x", single=task("a"), size="small", level="L2")
        self.start_engine()
        self.question("stalled")
        self.assertEqual(self.plans(), 0)

    def test_who_found_a_way_does_not_stop_the_team(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": {**ask("mejor en céntimos"), "status": "done"}})
        run_id = self.begin(agreed(OLD, task("a")))
        self.question("merge")
        self.assertEqual(self.plans(), 0)
        self.assertIn("mejor en céntimos", [m["text"] for m in self.store.all("SELECT text FROM messages WHERE run_id=? AND recipient='human'", run_id)])


class Halfway(Halted):
    """What a person or another agent does while the plan is made again."""

    def prompts(self) -> list[str]:
        """Every prompt that reaches a model from now on."""
        seen, real = [], invoke.Turn
        patch = mock.patch.object(invoke, "Turn", lambda prompt, *a, **k: seen.append(prompt) or real(prompt, *a, **k))
        patch.start()
        self.addCleanup(patch.stop)
        return seen

    def test_a_rejected_proposal_never_runs_without_a_yes(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)asked for these changes", "reply": "no es un plan"},
                    {"match": HALFWAY, "reply": agreed(NEW, task("api", what="Delete it all"))},
                    {"match": "Delete it all", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("api")), level="L1")
        first = self.question("plan")
        self.session.answer("no borres nada")
        again = self.wait(lambda: next((q for q in mail.open_questions(self.store) if q["id"] != first["id"]), None), what="another question")
        self.assertEqual((again["kind"], self.turns("api")), ("plan", 1))
        self.assertIn("No he podido cambiarlo", again["text"])
        self.session.answer("ok")
        self.question("merge")

    def test_a_delivery_answered_meanwhile_is_not_cancelled(self):
        for answer, written in (("aprobar", "1"), ("pon el título más grande", "2")):
            with self.subTest(answer):
                self.setUp()
                self.agents({"match": HALFWAY, "sleep": 2, "reply": agreed(NEW, task("api", scope=["api.txt"]))},
                            {"match": "Task: api(?s:.*)-> int", "write": {"api.txt": "1"}, "reply": reply()},
                            {"match": "Task: api", "sleep": 1.5, "reply": ask()},
                            {"match": "Task: web(?s:.*)más grande", "write": {"web.txt": "2"}, "reply": reply()},
                            {"match": "Task: web", "write": {"web.txt": "1"}, "reply": reply()})
                run_id = self.begin(agreed(OLD, task("api", scope=["api.txt"]), task("web", scope=["web.txt"])), level="L0")
                delivery = self.question("delivery")
                self.wait(lambda: f"plan:{run_id}" in self.engine.jobs, what="the planner")
                self.session.answer(answer, delivery["id"])
                self.assertIn("no se repite: web", self.question("plan")["text"])
                self.session.set_level("L2")
                self.question("merge")
                self.assertEqual((self.on_branch("web.txt"), self.on_branch("api.txt")), (written, "1"))

    def test_a_new_task_may_change_what_a_finished_one_proved(self):
        def has(text, name="base.py"):
            return ["python", "-c", f"assert {text!r} in open({name!r}).read()"]
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("cents", scope=["base.py"], after=["base"], verify=[has("cents")]))},
                    {"match": "Task: cents", "write": {"base.py": "# base cents\n"}, "reply": reply()},
                    {"match": "Task: base", "write": {"base.py": "# base euros\n"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        run_id = self.begin(agreed(OLD, task("base", scope=["base.py"], verify=[has("euros"), has("base")]), task("api", scope=["api.py"], after=["base"])))
        self.question("merge")
        self.assertEqual(self.store.find_task(run_id, "base")["verify"], [has("base")], "what still holds is still checked")
        self.assertTrue([m for m in self.store.all("SELECT text FROM messages WHERE type='fyi'") if "euros" in m["text"]], "the person knows")

    def test_an_ordinary_task_still_cannot_break_what_a_finished_one_proved(self):
        proof = [["python", "-c", "assert 'euros' in open('base.py').read()"]]
        self.agents({"match": "Task: cents", "write": {"base.py": "cents"}, "reply": reply()}, {"match": "Task: base", "write": {"base.py": "euros"}, "reply": reply()})
        self.begin(plan(task("base", scope=["base.py"], verify=proof), task("cents", scope=["base.py"], after=["base"])))
        self.question("stalled")

    def test_the_planner_can_bring_back_what_the_person_misses(self):
        seen = self.prompts()
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api"))}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("api"), task("extra", after=["api"], what="Export a CSV with headers")), level="L1")
        self.question("plan")
        self.session.answer("mantén también extra")
        self.wait(lambda: sum(HALFWAY in p for p in seen) == 2, what="the second planner")
        last = next(p for p in reversed(seen) if HALFWAY in p)
        self.assertIn("Export a CSV with headers", last)
        self.assertIn(OLD, last)

    def test_what_the_person_changes_meanwhile_is_kept(self):
        self.agents({"match": HALFWAY, "sleep": 2, "reply": agreed(NEW, task("api"), task("web", after=["api"]))}, {"match": "Task: api", "reply": ask()})
        run_id = self.begin(agreed(OLD, task("api"), task("web", after=["api"])), level="L1")
        self.wait(lambda: f"plan:{run_id}" in self.engine.jobs, what="the planner")
        self.wait(lambda: self.store.one("SELECT 1 FROM chats WHERE kind='plan'"), what="its turn")
        self.session.change_task("web", difficulty="advanced")
        self.assertIn("avanzado", self.question("plan")["text"])

    def test_a_dropped_task_is_nobody_s_teammate(self):
        seen = self.prompts()
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api", scope=["a"]), task("nueva", scope=["n"]))},
                    {"match": "Task: nueva", "write": {"n": "1"}, "reply": reply()},
                    {"match": "Task: api(?s:.*)-> int", "write": {"a": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("api", scope=["a"]), task("extra", after=["api"])))
        self.question("merge")
        self.assertNotIn("- extra", next(p for p in seen if "Task: nueva" in p))
        with self.assertRaisesRegex(ValueError, "No existe 'extra'"):
            self.session.send("extra", "hola")

    def test_nobody_touches_the_files_of_a_delivery_that_is_still_open(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)wait for the human's approval(?s:.*)- base:", "reply": agreed(NEW, task("api", scope=["shared.txt"]))},
                    {"match": "Task: base", "write": {"shared.txt": "base"}, "reply": reply()}, {"match": "Task: api", "sleep": 1.5, "reply": ask()})
        run_id = self.begin(agreed(OLD, task("base", scope=["shared.txt"]), task("api", scope=["api.txt"])), level="L0")
        self.assertIn("api irá después de base", self.question("plan")["text"])
        self.assertEqual(self.store.find_task(run_id, "api")["depends_on"], ["base"])

    def test_a_finished_agent_hears_the_new_agreement_when_it_goes_on(self):
        seen = self.prompts()
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api", scope=["api.txt"], after=["base"]))},
                    {"match": "Task: base", "write": {"base.txt": "1"}, "reply": reply()},
                    {"match": "Task: api(?s:.*)-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("base", scope=["base.txt"]), task("api", scope=["api.txt"], after=["base"])))
        self.question("merge")
        self.assertEqual(self.turns("base"), 1, "the news alone does not wake it")
        self.session.answer("base: pon también el precio")
        self.assertIn("-> int", self.wait(lambda: next((p for p in seen if "Task: base (continued)" in p), None), what="its next turn"))

    def test_the_planner_can_be_one_of_several_recipients(self):
        both = reply("waiting", "no se puede", [{"to": "@planner, web", "type": "request", "text": "precio no puede ser str"}])
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api", scope=["a"]), task("web", scope=["w"], after=["api"]))},
                    {"match": "Task: api(?s:.*)-> int", "write": {"a": "1"}, "reply": reply()}, {"match": "Task: api", "reply": both},
                    {"match": "Task: web", "write": {"w": "1"}, "reply": reply()})
        run_id = self.begin(agreed(OLD, task("api", scope=["a"]), task("web", scope=["w"], after=["api"])))
        self.question("merge")
        self.assertEqual(self.plans(), 1)
        self.assertIn("precio no puede ser str", [m["text"] for m in mail.delivered(self.store, run_id, "web")])

    def test_a_cancelled_correction_does_not_take_the_job_with_it(self):
        self.agents({"match": f"{HALFWAY}(?s:.*)Finished tasks:\\n- base", "reply": agreed(NEW, task("api", after=["base"]))},
                    {"match": "Task: base(?s:.*)ponlo en azul", "sleep": 20, "reply": reply()}, {"match": "Task: base", "write": {"base.txt": "1"}, "reply": reply()},
                    {"match": "Task: api(?s:.*)-> int", "write": {"api.txt": "1"}, "reply": reply()}, {"match": "Task: api", "sleep": 3, "reply": ask()})
        self.begin(agreed(OLD, task("base"), task("api", after=["base"])))
        self.wait(lambda: self.status("api") == "running", what="api at work")
        self.session.send("base", "ponlo en azul")
        self.wait(lambda: self.status("base") == "running", what="base at work")
        self.session.cancel_task("base")
        self.question("merge")
        self.assertEqual((self.status("api"), self.on_branch("base.txt")), ("done", "1"))

    def test_correcting_a_task_of_the_proposal_keeps_its_reasons(self):
        self.agents({"match": HALFWAY, "reply": agreed(NEW, task("api"), task("nueva", after=["api"]))}, {"match": "Task: api", "reply": ask()})
        self.begin(agreed(OLD, task("api")), level="L1")
        self.question("plan")
        self.session.change_task("nueva", difficulty="advanced")
        text = self.question("plan")["text"]
        for part in ("avanzado", "se rehace el plan", "tareas nuevas: nueva"):
            self.assertIn(part, text)

    def test_there_may_be_nothing_left_to_do(self):
        self.agents({"match": HALFWAY, "reply": agreed(NEW)}, {"match": "Task: base", "write": {"b": "1"}, "reply": reply()},
                    {"match": "Task: api", "reply": ask("no hace falta: base ya lo hace")})
        self.begin(agreed(OLD, task("base"), task("api", after=["base"])))
        self.assertNotIn("SIN TERMINAR", self.question("merge")["text"])


class CatchUp(TeamTest):
    """Partial work moves on top of what the team has now, and none of it is committed."""

    def folder(self, theirs: dict, mine: dict) -> tuple[dict, Path, str]:
        from flock.budget.quota import Quota
        from flock.control.engine import Engine
        run_id = self.session.start("x", plan=plan(task("a")))
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        self.eng, base = Engine(self.repo, self.session.config, self.store, quota), git.head(self.repo)
        tree = worktrees.create(self.repo, "a", "flock/x/a", base)
        for name, text in mine.items():
            (tree / name).write_text(text)
        for name, text in theirs.items():
            (self.repo / name).write_text(text)
        tip = git.commit_all(self.repo, "equipo")
        self.store.update("tasks", self.store.find_task(run_id, "a")["id"], worktree=str(tree), base_sha=base, note="antes")
        found = self.store.find_task(run_id, "a")
        self.store.meta(f"stale:{found['id']}", "1")
        self.eng._catch_up(found, tip)
        return self.store.task(found["id"]), tree, tip

    def test_together(self):
        now, tree, tip = self.folder({"api.txt": "api"}, {"nuevo.txt": "mío", "README.md": "hola\ny más\n"})
        self.assertEqual((git.head(tree), now["base_sha"], now["note"]), (tip, tip, "antes"))
        self.assertEqual(git.changed_files(tree, tip), ["README.md", "nuevo.txt"])
        self.assertTrue((tree / "api.txt").is_file())
        self.assertEqual(git.out(self.repo, "stash", "list"), "", "the person's list of stashes is not touched")

    def test_the_same_lines(self):
        now, tree, tip = self.folder({"README.md": "ellos\n"}, {"README.md": "yo\n"})
        self.assertIn("README.md", now["note"])
        self.assertEqual(worktrees.unresolved(tree), ["README.md"])
        (tree / "README.md").write_text("los dos\n")
        self.assertEqual(worktrees.unresolved(tree), [])
        self.eng._commit(now, tree)
        self.assertEqual(git.out(tree, "rev-list", "--count", f"{tip}..HEAD"), "1")

    def test_nothing_of_its_own(self):
        now, tree, tip = self.folder({"api.txt": "api"}, {})
        self.assertEqual((git.head(tree), git.changed_files(tree, tip), now["base_sha"]), (tip, [], tip))


class Check(unittest.TestCase):
    def test_finished_tasks_can_be_needed_but_not_planned(self):
        def check(*tasks):
            return plans.check(plan(*tasks), roles=set(), packs=set(), done={"base"}, taken={"rota"})
        self.assertTrue(check(task("a", after=["base"]))[0])
        self.assertIn("closed", check(task("base"))[1][0])
        self.assertIn("closed", check(task("rota"))[1][0])
        self.assertIn("unknown", check(task("a", after=["rota"]))[1][0])

    def test_only_a_plan_made_again_can_be_empty(self):
        self.assertFalse(plans.check(plan(), roles=set(), packs=set())[0])
        self.assertEqual(plans.check(plan(), roles=set(), packs=set(), done={"base"})[0]["tasks"], [])

    def test_no_task_is_called_like_the_planner(self):
        self.assertEqual(plans.safe_key("Planner"), "planner-task")


if __name__ == "__main__":
    unittest.main()
