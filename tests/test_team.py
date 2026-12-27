"""The team end to end, with fake agents: order, checks, mail, people, quota, crashes and conflicts."""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from flock.common import gate, git, paths
from flock.control import effort, engine, mail, results, size as sizes
from tests.helpers import TeamTest, plan, reply, task

READ = ["python", "-c"]


class HappyPath(TeamTest):
    def test_plan_approval_dependency_and_merge(self):
        self.agents(
            {"match": "Goal:.*tienda", "reply": plan(
                task("api", scope=["api.py"], verify=[[*READ, "import api"]]),
                task("web", scope=["web.py"], after=["api"], verify=[[*READ, "import web; assert web.v == 2"]]))},
            {"match": "Task: api", "write": {"api.py": "v = 1\n"}, "reply": reply(summary="api.v vale 1")},
            {"match": "Task: web.*api: api.v vale 1", "write": {"web.py": "import api\nv = api.v + 1\n"}, "reply": reply()})
        self.session.start("una tienda")
        self.start_engine()
        question = self.question("plan")
        self.assertIn("web", question["text"])
        self.assertEqual(self.store.all("SELECT * FROM turns WHERE kind='worker'"), [], "nobody works before approval")
        self.session.answer("ok")
        self.question("merge")
        self.assertFalse((self.repo / "web.py").exists(), "main is untouched until the human merges")
        self.session.merge()
        self.assertEqual((self.repo / "web.py").read_text(), "import api\nv = api.v + 1\n")
        self.assertEqual(self.store.last_run()["status"], "merged")
        self.assertEqual(git.out(self.repo, "worktree", "list").count("\n"), 0, "worktrees are removed")

    def test_a_job_without_a_request_is_not_started(self):
        with self.assertRaisesRegex(ValueError, "Escribe"):
            self.session.start(" \n ")
        self.assertIsNone(self.store.last_run())

    def test_the_results_of_a_merged_job_are_only_its_own(self):
        """With its branch gone, they were read from the person's branch, with all that came later."""
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")

        def commit(name: str, text: str) -> None:
            (self.repo / name).write_text(text)
            git.run(self.repo, "add", name)
            git.run(self.repo, "commit", "-qm", name)
        commit("antes.txt", "de la persona, mientras tanto")
        self.session.merge()
        commit("a.txt", "cambiado luego")
        commit("luego.txt", "otro trabajo")
        run = self.store.last_run()
        self.assertEqual([f["name"] for f in results.of(self.session, run)["files"]], ["a.txt"])
        self.assertEqual(results.text(self.session, run, "a.txt"), "1")
        self.assertNotIn("luego", results.diff(self.session, run))

    def test_rejected_plan_is_revised_with_notes(self):
        self.agents(
            {"match": "asked for these changes:\nmenos", "reply": plan(task("uno"))},
            {"match": "Goal:", "reply": plan(task("uno", scope=["a"]), task("dos", scope=["b"]))})
        self.session.start("algo")
        self.start_engine()
        self.question("plan")
        self.session.answer("menos tareas")
        self.wait(lambda: len(self.store.tasks(self.store.last_run()["id"])) == 1)
        self.question("plan")

    def test_each_new_plan_knows_everything_that_was_asked(self):
        self.agents(
            {"match": "changes:\nusa SQLite\n\nmenos", "reply": plan(task("tres"))},
            {"match": "changes:\nusa SQLite", "reply": plan(task("dos"))},
            {"match": "Goal:", "reply": plan(task("uno"))})
        self.session.start("algo")
        self.start_engine()
        for said, key in (("usa SQLite", "dos"), ("menos tareas", "tres")):
            self.question("plan")
            self.session.answer(said)
            self.wait(lambda: self.store.tasks(self.store.last_run()["id"])[0]["key"] == key, what=key)

    def test_with_nobody_there_the_planner_does_not_ask(self):
        self.agents({"match": "Goal:.*Nobody can answer", "reply": plan(task("solo"))}, {"match": "Task: solo", "write": {"a": "1"}, "reply": reply()})
        self.session.start("algo", level="L3")
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.status("solo"), "done")

    def test_invalid_plan_gets_one_repair(self):
        self.agents(
            {"match": "was rejected.*That plan:.*Do a", "reply": plan(task("a"))},
            {"match": "Goal:", "reply": plan(task("a", after=["b"]), task("b", after=["a"]))})
        self.session.start("algo", level="L2")
        self.start_engine()
        self.question("merge")


class Checks(TeamTest):
    def test_failure_goes_back_to_the_same_session_with_a_stronger_model(self):
        self.agents(
            {"match": "did not pass.*boom", "write": {"a.py": "ok = True\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": "raise SystemExit('boom')\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", verify=[[*READ, "import a"]])))
        self.start_engine()
        self.question("merge")
        turns = self.store.all("SELECT * FROM turns ORDER BY id")
        self.assertEqual([t["escalated"] for t in turns], [0, 1])
        self.assertEqual(turns[1]["effort"], "high")
        self.assertEqual(turns[0]["account"], turns[1]["account"])

    def final_review_of(self, file: str) -> list[str]:
        """The final review of one file, with a pack for HTML that brings a guide. Says whether the reviewer had it."""
        folder = paths.user_home() / "packs" / "web"
        folder.mkdir(parents=True)
        (folder / "guide.md").write_text("LOOK AT THE FORMS", encoding="utf-8")
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "web", "version": "1", "title": "Web", "description": "x", "applies_to": ["**/*.html"], "default_variant": "all",
            "variants": {"all": {"title": "All", "gates": []}}, "gates": [], "code_review": ["guide.md"]}), encoding="utf-8")
        self.session.config["packs"], self.session.config["critic"]["mode"] = {"web": True}, "final"
        self.agents(
            {"match": "You review a change(?s:.*)LOOK AT THE FORMS", "reply": {"verdict": "PASS", "summary": "with guide", "issues": []}},
            {"match": "You review a change", "reply": {"verdict": "PASS", "summary": "without guide", "issues": []}},
            {"match": "Task: a", "write": {file: "\n".join(f"# {n}" for n in range(40))}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=[file])))
        self.start_engine()
        self.question("merge")
        return [e for e in self.events("gate") if "guide" in e]

    def test_a_pack_teaches_the_final_review(self):
        self.assertIn("with guide", self.final_review_of("a.html")[0])

    def test_a_pack_that_does_not_apply_stays_out_of_the_final_review(self):
        self.assertIn("without guide", self.final_review_of("a.py")[0])

    def test_two_reviewers_speak_before_the_author_corrects(self):
        """Each sees only its own pictures, a review without pictures is skipped, and their findings arrive together."""
        folder = paths.user_home() / "packs" / "eyes"
        folder.mkdir(parents=True)
        shot = ("import json, pathlib, sys\nout = pathlib.Path(sys.argv[1])\nshots = [out / 'page.png', out / 'motion_x.png']\n"
                "[s.write_bytes(b'x') for s in shots]\n"
                "print(json.dumps({**json.loads(sys.argv[2]), 'evidence_paths': [str(s) for s in shots]}))\n")
        (folder / "shot.py").write_text(shot, encoding="utf-8")
        for name in ("LOOKS", "MOVES", "SOUNDS"):
            (folder / f"{name}.md").write_text(f"You judge {name}", encoding="utf-8")
        (folder / "bar.md").write_text("THE BAR", encoding="utf-8")
        reviews = [{"id": f"eyes:{n.lower()}", "stage": "llm", "rubric": f"{n}.md", "images_from": "eyes:shot", "images": p, "attach": ["bar.md"]}
                   for n, p in (("LOOKS", "page*"), ("MOVES", "motion_*"), ("SOUNDS", "*.wav"))]
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "eyes", "version": "1", "title": "Eyes", "description": "x", "applies_to": ["**/*.html"], "default_variant": "all",
            "variants": {"all": {"title": "All", "gates": ["eyes:shot", *[r["id"] for r in reviews]]}},
            "gates": [{"id": "eyes:shot", "stage": "runtime", "command": ["{python}", "{pack}/shot.py", "{artifacts}", json.dumps(gate.result("eyes:shot", "PASS"))]},
                      *reviews]}), encoding="utf-8")
        self.session.config["packs"] = {"eyes": True}
        self.session.config["critic"]["mode"] = "final"

        def issue(text):
            return {"verdict": "REVISE", "summary": text, "issues": [
                {"severity": "P1", "file": None, "line": None, "rule": "x", "message": text, "fix_hint": None}]}
        self.agents(
            {"match": "You judge LOOKS(?s:.*)THE BAR", "times": 1, "reply": issue("the title is small")},
            {"match": "You judge MOVES(?s:.*)THE BAR", "times": 1, "reply": issue("the box jumps")},
            {"match": "You judge|You review", "reply": {"verdict": "PASS", "summary": "bien", "issues": []}},
            {"match": "the title is small(?s:.*)the box jumps", "write": {"a.html": "<p>dos</p>"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.html": "<p>uno</p>"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.html"], packs=["eyes"])))
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("a.html"), "<p>dos</p>")
        self.assertEqual(len(self.store.all("SELECT * FROM turns WHERE kind='worker'")), 2, "one correction for both")
        self.assertEqual({g["verdict"] for g in self.store.all("SELECT * FROM gates WHERE gate='eyes:sounds'")}, {"SKIPPED"})

    def test_only_the_task_with_the_pack_answers_for_how_it_looks(self):
        """Another task may touch a page: the look of the product is not its work."""
        folder = paths.user_home() / "packs" / "eyes"
        folder.mkdir(parents=True)
        (folder / "shot.py").write_text("import sys\nprint(sys.argv[1])\n", encoding="utf-8")
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "eyes", "version": "1", "title": "Eyes", "description": "x", "applies_to": ["**/*.html"],
            "default_variant": "all", "variants": {"all": {"title": "All", "gates": ["eyes:shot"]}},
            "gates": [{"id": "eyes:shot", "stage": "runtime",
                       "command": ["{python}", "{pack}/shot.py", json.dumps(gate.result("eyes:shot", "PASS"))]}]}), encoding="utf-8")
        self.session.config["packs"] = {"eyes": True}
        self.agents({"match": "Task: web", "write": {"a.html": "<p>a</p>"}, "reply": reply()},
                    {"match": "Task: admin", "write": {"admin.html": "<p>b</p>"}, "reply": reply()})
        self.session.start("x", plan=plan(task("web", scope=["a.html"], packs=["eyes"]), task("admin", scope=["admin.html"])))
        self.start_engine()
        self.question("merge")
        ids = {t["id"]: t["key"] for t in self.store.all("SELECT * FROM tasks")}
        seen = {ids.get(g["task_id"]) for g in self.store.all("SELECT * FROM gates WHERE gate='eyes:shot'")}
        self.assertEqual(seen, {"web"})

    def looks(self, *verdicts, rounds: int, extra=()) -> list[str]:
        """Each review answers the next verdict: a list of severities, empty to approve. Each correction writes the next version.
        Returns the versions that were reviewed, in order."""
        self.session.config["critic"].update(mode="task")
        self.agents(*extra, *({"match": f"You review a change(?s:.*)v = {n}\\b", "reply": {
            "verdict": "REVISE" if found else "PASS", "summary": f"mirada {n}", "issues": [
                {"severity": s, "file": "a.py", "line": 1, "rule": "bug", "message": f"fallo {n}.{k}", "fix_hint": None} for k, s in enumerate(found)]}}
            for n, found in enumerate(verdicts, 1)),
            *({"match": f"Task: a \\(continued(?s:.*)fallo {n}\\.", "write": {"a.py": f"v = {n + 1}\n"}, "reply": reply()} for n in range(1, len(verdicts) + 1)),
            {"match": "Task: a", "write": {"a.py": "v = 1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")), rounds=rounds)
        self.start_engine()
        self.question("merge")
        return [g["result"]["summary"] for g in self.store.all("SELECT * FROM gates WHERE gate='critic' ORDER BY id")]

    def test_the_last_correction_is_reviewed_too(self):
        self.assertEqual(len(self.looks(["P1"], [], rounds=1)), 2)
        self.assertEqual(self.on_branch("a.py"), "v = 2\n")

    def test_corrections_stop_at_the_limit(self):
        self.assertEqual(len(self.looks(["P0", "P1"], ["P0"], ["P1"], [], rounds=2)), 3)
        self.assertEqual(self.on_branch("a.py"), "v = 3\n")

    def test_a_worse_correction_is_thrown_away(self):
        self.assertEqual(len(self.looks(["P0"], ["P1"], ["P0", "P1"], [], rounds=5)), 3, "it stops when it gets worse")
        self.assertEqual(self.on_branch("a.py"), "v = 2\n")
        self.assertIn("fallo 2.0", self.question("merge")["text"], "the person knows what is left")

    def test_many_rounds_are_not_a_stalled_task(self):
        self.assertEqual(len(self.looks(*[["P1"]] * 5, [], rounds=6)), 6)
        self.assertEqual(self.on_branch("a.py"), "v = 6\n")

    def test_going_back_never_loses_what_the_person_asked(self):
        """The message arrives with the correction, so the version before it is no longer a candidate."""
        original, sent = engine.Engine._gate_failed, []

        def failed(eng, task, res, **more):
            if not sent:
                sent.extend(mail.send(self.store, run_id=task["run_id"], sender="human", to="a", type="feedback", text="en rojo"))
            original(eng, task, res, **more)
        with mock.patch.object(engine.Engine, "_gate_failed", failed):
            self.assertEqual(len(self.looks(["P1"], ["P0", "P0"], [], rounds=1)), 3)
        self.assertEqual(self.on_branch("a.py"), "v = 3\n")

    def test_a_rejected_finding_is_not_reviewed_twice(self):
        self.session.config["critic"]["mode"] = "task"
        self.agents({"match": "You review a change", "reply": self.REVISE},
                    {"match": "Task: a \\(continued", "reply": reply(summary="y no hace falta")},
                    {"match": "Task: a", "write": {"a.py": "x = 1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertEqual(len(self.store.all("SELECT * FROM gates WHERE gate='critic'")), 1)

    def test_one_commit_per_task(self):
        self.session.config["critic"]["mode"] = "task"
        self.agents(
            {"match": "You review a change", "times": 1, "reply": self.REVISE},
            {"match": "Task: a \\(continued", "write": {"a.py": "y = 1\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": "x = 1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertEqual(git.out(self.repo, "rev-list", "--count", "--no-merges", f"main..{self.store.last_run()['branch']}"), "1")
        self.assertEqual(self.on_branch("a.py"), "y = 1\n")

    def test_same_error_three_times_stops_and_a_hint_resumes(self):
        self.agents(
            {"match": "from human: prueba otra cosa", "write": {"a.py": "ok = 1\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": "1/0\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", verify=[[*READ, "import a"]])))
        self.start_engine()
        self.assertIn("mismo error 3 veces", self.question("stalled")["text"])
        self.assertEqual(len(self.store.all("SELECT * FROM turns")), 3)
        self.session.answer("prueba otra cosa")
        self.question("merge")

    def test_secret_never_reaches_git_and_freezes_new_workers(self):
        key = "sk-" + "a1B2" * 8
        self.agents(
            {"match": "Task: a \\(continued", "write": {"a.py": "import os\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": f"k = '{key}'\n"}, "reply": reply()},
            {"match": "Task: b", "write": {"b.py": "1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.py"]), task("b", scope=["b.py"], after=["a"])))
        self.start_engine()
        alert = self.question("alert")
        self.assertNotIn(key, alert["text"])
        self.assertEqual(git.run(self.repo, "log", "--all", "-S", key, "--oneline").stdout, "")
        self.session.answer("visto")
        self.question("merge")
        self.assertEqual(self.on_branch("a.py"), "import os\n")

    def test_out_of_scope_goes_back_to_the_worker(self):
        self.agents(
            {"match": "guard.scope README", "write": {"README.md": "hola\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": "1\n", "README.md": "otro\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.py"])))
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("README.md"), "hola\n")

    def test_merge_conflict_is_resolved_by_the_worker(self):
        self.agents(
            {"match": "Task: b \\(continued.*conflict markers", "write": {"a.py": "v = 1\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": "v = 1\n"}, "reply": reply()},
            {"match": "Task: b", "sleep": 2, "write": {"b.py": "import a\n", "a.py": "v = 2\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.py"]), task("b", scope=["b.py"])))
        self.store.execute("UPDATE tasks SET scope='[]' WHERE key='b'")  # So both can touch a.py.
        self.start_engine()
        self.question("merge")
        self.assertTrue(self.events("conflict"))
        self.assertEqual((self.on_branch("a.py"), self.on_branch("b.py")), ("v = 1\n", "import a\n"))

    def test_work_that_breaks_the_rest_is_not_integrated(self):
        check = [*READ, "import glob; assert len(glob.glob('*.cfg')) < 2"]
        self.agents(
            {"match": "Task: b \\(continued.*fails together", "delete": ["b.cfg"], "write": {"b.txt": "1"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.cfg": "1"}, "reply": reply()},
            {"match": "Task: b", "sleep": 2, "write": {"b.cfg": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.*"], verify=[check]), task("b", scope=["b.*"], verify=[check])))
        self.start_engine()
        self.question("merge")
        self.assertIn("a.cfg", git.out(self.repo, "ls-tree", "--name-only", self.store.last_run()["branch"]))
        self.assertNotIn("b.cfg", git.out(self.repo, "ls-tree", "--name-only", self.store.last_run()["branch"]))

    BODY = "".join(f"x{n} = {n}\n" for n in range(30))
    REVISE = {"verdict": "REVISE", "summary": "falta y", "issues": [
        {"severity": "P1", "file": "a.py", "line": 1, "rule": "bug", "message": "no define y", "fix_hint": None}]}

    def test_final_review_goes_back_to_the_author_in_the_same_session(self):
        self.session.config["critic"]["mode"] = "final"
        self.agents(
            {"match": "You review a change", "reply": self.REVISE},
            {"match": "Task: a \\(continued.*no define y", "write": {"a.py": self.BODY + "y = 1\n"}, "reply": reply()},
            {"match": "Task: ([ab])", "times": 1, "write": {"a.py": self.BODY}, "reply": reply()},
            {"match": "Task: b", "write": {"b.py": "1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.py"]), task("b", scope=["b.py"], after=["a"])))
        self.start_engine()
        self.question("merge")
        self.assertIn("y = 1", self.on_branch("a.py"))
        self.assertEqual(len(self.store.tasks(self.store.last_run()["id"])), 2)

    def review(self, *rules: dict) -> list[str]:
        """Run a job whose first review comes back empty. Returns the conversation of each review turn."""
        self.session.config["critic"]["mode"] = "final"
        self.agents({"match": "You review a change", "reply": ""}, *rules, {"match": "Task: a", "write": {"a.py": self.BODY}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        logs = (self.repo / ".flock" / "runs" / self.store.last_run()["id"] / "final").glob("*_critic.log")
        lines = [json.loads(ln) for log in logs for ln in log.read_text(encoding="utf-8").splitlines() if ln.startswith("{")]
        return [e["thread_id"] for e in lines if e["type"] == "thread.started"]

    def test_an_empty_review_is_asked_again_in_the_same_conversation(self):
        turns = self.review({"match": "ended without a review", "reply": {"verdict": "PASS", "summary": "Leído y correcto", "issues": []}})
        self.assertEqual((len(turns), len(set(turns))), (2, 1))
        self.assertIn("revisión final: PASS · Leído y correcto", self.events("gate")[-1])

    def test_a_review_that_stays_empty_is_not_an_approval(self):
        self.assertEqual(len(self.review({"match": "ended without a review", "reply": ""})), 2, "it insists only once")
        self.assertIn("revisión final: ESCALATE", self.events("gate")[-1])

    def test_each_finding_goes_to_the_author_of_that_file(self):
        self.session.config["critic"]["mode"] = "final"
        both = {**self.REVISE, "issues": [*self.REVISE["issues"], {**self.REVISE["issues"][0], "file": "b.py", "message": "no define z"}]}
        self.agents(
            {"match": "You review a change", "reply": both},
            {"match": "Task: a \\(continued(?!.*define z).*define y", "write": {"a.py": self.BODY + "y = 1\n"}, "reply": reply()},
            {"match": "Task: b \\(continued(?!.*define y).*define z", "write": {"b.py": "z = 1\n"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.py": self.BODY}, "reply": reply()}, {"match": "Task: b", "write": {"b.py": "1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.py"]), task("b", scope=["b.py"])))
        self.start_engine()
        self.question("merge")
        self.assertIn("y = 1", self.on_branch("a.py"))
        self.assertEqual(self.on_branch("b.py"), "z = 1\n")

    def test_an_author_may_reject_a_finding_without_another_turn(self):
        self.session.config["critic"]["mode"] = "final"
        self.agents(
            {"match": "You review a change", "reply": self.REVISE},
            {"match": "Task: a \\(continued", "reply": reply(summary="y no hace falta")},
            {"match": "Task: a", "write": {"a.py": self.BODY}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("y no hace falta", self.question("merge")["text"])
        self.assertEqual(len(self.store.all("SELECT * FROM turns WHERE kind='worker'")), 2)

    def test_planner_questions_are_asked_even_in_l2(self):
        self.agents({"match": "Goal:", "reply": {**plan(task("a")), "questions": ["¿Con o sin IVA?"]}})
        self.session.start("algo", level="L2")
        self.start_engine()
        self.assertIn("IVA", self.question("plan")["text"])


class Mail(TeamTest):
    def test_worker_asks_another_and_waits_without_spending(self):
        self.agents(
            {"match": "Task: b \\(continued.*usa el puerto 81", "write": {"b.py": "p = 81\n"}, "reply": reply()},
            {"match": "Task: a.*request from b: puerto", "reply": reply(messages=[{"to": "b", "type": "answer", "text": "usa el puerto 81"}])},
            {"match": "Task: a", "write": {"a.py": "p = 81\n"}, "reply": reply()},
            {"match": "Task: b", "sleep": 1, "reply": reply("waiting", messages=[{"to": "a", "type": "request", "text": "puerto?"}])})
        self.session.start("x", plan=plan(task("a", scope=["a.py"]), task("b", scope=["b.py"])))
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("b.py"), "p = 81\n")
        self.assertEqual(len(self.store.all("SELECT * FROM turns")), 4)

    def test_two_workers_waiting_for_each_other_do_not_hang(self):
        self.agents(
            {"match": "Nobody can answer", "write": {"r.py": "1\n"}, "reply": reply()},
            {"match": "Task: a", "reply": reply("waiting")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")

    def test_an_empty_answer_leaves_the_question_open(self):
        """It closed the question, nobody acted on it, and the job waited for ever."""
        self.agents({"match": "answer from human: azul", "write": {"c.txt": "azul"}, "reply": reply()},
                    {"match": "Task: a", "reply": reply("question", question={"text": "¿Color?", "options": ["azul", "rojo"]})})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("worker")
        with self.assertRaisesRegex(ValueError, "vacía"):
            self.session.answer("  ")
        self.session.answer("azul")
        self.question("merge")

    def test_only_the_human_reads_that_a_name_does_not_exist(self):
        run_id = self.session.start("x", plan=plan(task("a")))
        mail.send(self.store, run_id=run_id, sender="b", to="a,nadie", type="fyi", text="hola")
        got = {m["recipient"]: m["text"] for m in self.store.all("SELECT * FROM messages")}
        self.assertEqual(got["a"], "hola")
        self.assertIn("'nadie'", got["human"])

    def test_question_to_the_human(self):
        self.agents(
            {"match": "answer from human: azul", "write": {"c.txt": "azul"}, "reply": reply()},
            {"match": "Task: a", "reply": reply("question", question={"text": "¿Color?", "options": ["azul", "rojo"]})})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertEqual(self.question("worker")["options"], ["azul", "rojo"])
        time.sleep(1)
        self.assertEqual(len(self.store.all("SELECT * FROM turns")), 1, "waiting spends nothing")
        self.session.answer("1")
        self.question("merge")
        self.assertEqual(self.on_branch("c.txt"), "azul")

    def test_urgent_interrupts_and_keeps_partial_work(self):
        self.agents(
            {"match": "Task: a \\(continued.*interrupted.*URGENT\\): para", "write": {"b.txt": "2"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "1"}, "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.wait(lambda: self.store.find_task(self.store.last_run()["id"], "a")["session_id"])
        time.sleep(0.5)
        started = time.time()
        self.session.send("a", "para y haz b", urgent=True)
        self.question("merge")
        self.assertLess(time.time() - started, 20)
        self.assertEqual((self.on_branch("a.txt"), self.on_branch("b.txt")), ("1", "2"))

    def test_not_now_costs_nothing(self):
        """The button of the merge question used to send "ahora no" to an agent as a correction."""
        self.agents({"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("x", level="L0", plan=plan(task("a")))
        self.start_engine()
        delivery = self.question("delivery")
        self.session.answer("ahora no", delivery["id"])
        time.sleep(1)
        self.assertEqual(self.question("delivery")["id"], delivery["id"], "nothing was decided, so it is still open")
        self.session.answer("vale", delivery["id"])
        self.session.answer("ahora no", self.question("merge")["id"])
        time.sleep(1)
        self.assertEqual(self.store.last_run()["status"], "review")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='worker'")["n"], 1)
        self.session.merge()

    def test_a_long_message_arrives_whole(self):
        from flock.control import mail
        run = self.session.start("x", plan=plan(task("a")))
        mail.send(self.store, run_id=run, sender="human", to="a", type="feedback", text="x" * 9000 + "FIN")
        self.assertTrue(mail.pending(self.store, run, "a")[0]["text"].endswith("FIN"))

    def test_comments_on_the_result_become_work(self):
        self.agents(
            {"match": "Task: a \\(continued.*en mayusculas", "write": {"a.txt": "HOLA"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "hola"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.question("merge")
        eng.end()
        self.session.answer("en mayusculas")
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("a.txt"), "HOLA")

    def test_a_comment_can_name_the_task(self):
        self.agents(
            {"match": "Task: b \\(continued.*mas grande", "write": {"b.txt": "GRANDE"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "a"}, "reply": reply()}, {"match": "Task: b", "write": {"b.txt": "b"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"])))
        self.start_engine()
        self.question("merge")
        self.session.answer("b: mas grande")
        self.session.ensure_supervisor() if not self.store.supervisor_alive() else None
        self.wait(lambda: git.run(self.repo, "show", f"{self.store.last_run()['branch']}:b.txt").stdout == "GRANDE")

    def test_timer_wakes_a_finished_worker(self):
        self.agents(
            {"match": "Task: a \\(continued.*revisa", "write": {"b.txt": "2"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.wait(lambda: self.store.one("SELECT 1 x FROM tasks WHERE key='a' AND status='done'"))
        mail.add_timer(self.store, run_id=self.store.last_run()["id"], to="a", text="revisa", delay_s=0.5)
        self.wait(lambda: git.ok(self.repo, "cat-file", "-e", f"{self.store.last_run()['branch']}:b.txt"))


class Persistence(TeamTest):
    def test_an_agent_that_stops_early_continues_while_it_makes_progress(self):
        self.agents(
            {"match": "Task: a \\(cont", "times": 1, "write": {"b.txt": "1"}, "reply": reply("blocked", summary="falta c")},
            {"match": "Unfinished work is not a blocker", "write": {"c.txt": "1"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply("blocked", summary="falta la mitad")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertEqual(len(self.events("nudge")), 2)

    def test_a_real_blocker_reaches_the_human(self):
        self.agents({"match": "Task: a", "reply": reply("blocked", summary="no hay red")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("no hay red", self.question("stalled")["text"])


class Limits(TeamTest):
    def test_quota_error_moves_the_task_to_another_account(self):
        self.agents(
            {"match": "Another agent started this task", "write": {"b.txt": "2"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "1"}, "fail": "HTTP 429: rate limit, try again in 2h"})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        self.assertEqual([t["account"] for t in self.store.all("SELECT * FROM turns ORDER BY id")], ["uno", "dos"])
        self.assertEqual(self.on_branch("a.txt"), "1", "partial work survives the change of account")

    def test_messages_reach_the_account_that_takes_over(self):
        """The first agent had read them, and the second one starts a new conversation: they were lost."""
        self.agents(
            {"match": "Another agent started this task.*feedback from human: usa azul", "write": {"c.txt": "azul"}, "reply": reply()},
            {"match": "Another agent started this task", "write": {"c.txt": "rojo"}, "reply": reply()},
            {"match": "Task: a", "fail": "HTTP 429: rate limit, try again in 2h"})
        self.session.start("x", plan=plan(task("a")))
        self.session.send("a", "usa azul")
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("c.txt"), "azul")

    NO_MODEL = 'invalid model selection (--model "mock" --effort ""): model mock is not recognized as a known model or custom model in settings'

    def test_an_account_without_the_model_passes_the_task_on_at_once(self):
        self.agents({"match": "Task: a", "times": 1, "fail": self.NO_MODEL}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a"), task("b", after=["a"])))
        self.start_engine()
        self.question("merge")
        self.assertEqual([t["account"] for t in self.store.all("SELECT * FROM turns ORDER BY id")], ["uno", "dos", "dos"], "asked only once")
        self.assertEqual(self.store.find_task(self.store.last_run()["id"], "a")["attempt"], 0, "it does not spend an attempt")
        self.assertIn("uno no ofrece el modelo mock", self.events("account")[0])
        self.assertIn("No usa uno: mock no está entre sus modelos", self.events("turn")[1])

    def test_a_hiccup_of_the_service_does_not_end_the_job(self):
        """Seen for real: a 404 before the first word while planning, and the same request worked a minute later."""
        self.agents({"match": "Goal:", "times": 1, "fail": "NOT_FOUND (code 404): Requested entity was not found.", "usage": [0, 0, 0]},
                    {"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "x"}, "reply": reply()})
        self.session.start("algo", level="L2")
        self.start_engine()
        self.question("merge")
        self.assertEqual(len(self.events("retry")), 1)

    def test_when_no_account_has_the_model_the_person_knows_why(self):
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "fail": self.NO_MODEL})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.assertIn("dos: mock no está entre sus modelos", self.question("stalled")["text"])
        self.assertEqual(len(self.store.all("SELECT * FROM turns")), 2)

    def test_budget_pauses_until_extended(self):
        for account in self.session.config["accounts"].values():
            account["billing"] = "api"
        self.session.config["pricing"]["mock"] = {"input_per_1m": 1e4, "cached_per_1m": 1e4, "output_per_1m": 1e4}
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()},
                    {"match": "Task: b", "write": {"b.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"], after=["a"])), budget=5)
        self.start_engine()
        self.question("budget")
        self.assertNotEqual(self.status("b"), "done")
        self.session.answer("ampliar")
        self.wait(lambda: self.status("b") == "done")

    def test_more_time_does_not_bring_a_money_limit_that_nobody_set(self):
        for account in self.session.config["accounts"].values():
            account["billing"] = "api"
        self.session.config["pricing"]["mock"] = {"input_per_1m": 1e4, "cached_per_1m": 1e4, "output_per_1m": 1e4}
        self.session.config["limits"].update(max_run_m=60, max_budget_usd=0)
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "write": {"b.txt": "1"}, "reply": reply()})
        run_id = self.session.start("x", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"], after=["a"])))
        self.start_engine()
        self.wait(lambda: self.store.spent(run_id)["usd"] > 0)
        self.store.meta(f"deadline:{run_id}", "1")
        question = self.question("budget")
        self.assertIn("tiempo", question["text"])
        self.session.answer("ampliar")
        self.question("merge")
        self.assertFalse(self.store.run(run_id)["budget_usd"])

    def test_l3_never_waits_for_a_person_until_the_merge(self):
        self.agents(
            {"match": "No human is available", "write": {"a.txt": "1"}, "reply": reply()},
            {"match": "Task: a", "reply": reply("question", question={"text": "¿?", "options": ["x", "y"]})},
            {"match": "Task: b", "reply": reply("blocked")})
        self.session.start("x", level="L3", plan=plan(task("a", scope=["a.txt"]), task("b", scope=["b.txt"])))
        self.start_engine()
        self.assertIn("b: SIN TERMINAR", self.question("merge")["text"])


class Recovery(TeamTest):
    def test_supervisor_dies_and_another_continues(self):
        self.agents(
            {"match": "Task: a \\(continued.*cut off by a restart", "write": {"b.txt": "2"}, "reply": reply()},
            {"match": "Task: a", "write": {"a.txt": "1"}, "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        run_id = self.store.last_run()["id"]
        self.wait(lambda: self.store.find_task(run_id, "a")["session_id"])
        time.sleep(0.5)
        eng.end()
        # As a crash leaves it: the row still says running.
        self.store.execute("UPDATE tasks SET status='running'")
        self.start_engine()
        self.question("merge")
        self.assertEqual((self.on_branch("a.txt"), self.on_branch("b.txt")), ("1", "2"))

    def test_stop_ends_agents_and_keeps_branches(self):
        self.agents({"match": "Task: a", "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        self.wait(lambda: self.status("a") == "running")
        self.session.stop()
        self.wait(lambda: not eng.jobs, timeout=15)
        self.assertEqual(self.status("a"), "cancelled")

    def test_pause_loses_nothing_and_resume_goes_on(self):
        self.agents({"match": "Task: a \\(continued", "write": {"b.txt": "2"}, "reply": reply()},
                    {"match": "Task: a", "write": {"a.txt": "1"}, "sleep": 60, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        eng = self.start_engine()
        run_id = self.store.last_run()["id"]
        self.wait(lambda: self.store.find_task(run_id, "a")["session_id"])
        time.sleep(0.5)
        self.session.pause()
        self.wait(lambda: not self.store.supervisor_alive() or not eng.jobs, timeout=15)
        self.assertEqual((self.store.run(run_id)["status"], self.status("a")), ("paused", "ready"))
        eng.end()
        self.session.resume()
        self.question("merge")
        self.assertEqual((self.on_branch("a.txt"), self.on_branch("b.txt")), ("1", "2"))

    def test_an_answer_given_during_a_pause_is_not_lost(self):
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x")
        eng = self.start_engine()
        question = self.question("plan")
        self.session.pause()
        self.session.answer("ok", question["id"])
        time.sleep(1)
        eng.end()
        self.session.resume()
        self.question("merge")

    def test_a_merge_of_the_person_that_is_half_done_is_not_touched(self):
        """`flk merge` ended with `git merge --abort`, which threw away the conflicts they had already solved."""
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        for branch, text in (("otra", "suyo\n"), ("main", "mio\n")):
            git.run(self.repo, "checkout", "-q", *(["-b"] if branch == "otra" else []), branch)
            (self.repo / "README.md").write_text(text)
            git.run(self.repo, "commit", "-qam", branch)  # Not commit_all: here nothing ignores Flock's own folder.
        git.run(self.repo, "merge", "otra", check=False)
        (self.repo / "README.md").write_text("resuelto a mano\n")
        git.run(self.repo, "add", "README.md")
        with self.assertRaisesRegex(ValueError, "a medias"):
            self.session.merge()
        self.assertEqual((self.repo / "README.md").read_text(), "resuelto a mano\n")
        git.run(self.repo, "commit", "-qm", "su fusión")
        self.session.merge()
        self.assertEqual((self.repo / "a.txt").read_text(), "1")

    def test_a_cancelled_job_can_be_reopened(self):
        """`flk stop` once threw away the way back to a job that was almost done."""
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "times": 1, "reply": reply("question", question={"text": "¿Azul?", "options": ["sí"]})},
                    {"match": "Task: b", "write": {"b.txt": "2"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a"), task("b", after=["a"])))
        eng = self.start_engine()
        question = self.question("worker")
        self.session.stop()
        self.wait(lambda: not self.store.supervisor_alive() or not eng.jobs)
        eng.end()
        self.assertEqual(self.store.last_run()["status"], "cancelled")
        self.session.resume()
        self.assertEqual((self.status("a"), self.question("worker")["id"]), ("done", question["id"]), "what was done is done and its question is open again")
        self.session.answer("sí", question["id"])
        self.question("merge")
        self.assertEqual((self.on_branch("a.txt"), self.on_branch("b.txt")), ("1", "2"))


class Several(TeamTest):
    """More than one job: in the same project they take turns, and between projects they share the accounts."""

    def test_the_next_job_starts_by_itself_on_the_result_of_the_first(self):
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()},
                    {"match": "Task: b", "write": {"b.txt": "2"}, "reply": reply()}, {"match": "Task: c", "write": {"c.txt": "3"}, "reply": reply()})
        self.session.start("# Uno\n\ndetalles", plan=plan(task("a")))
        second = self.session.start("dos", plan=plan(task("b", verify=[["python", "-c", "open('a.txt')"]])))
        third = self.session.start("tres", plan=plan(task("c")))
        self.assertEqual([r["id"] for r in self.store.queue()], [second, third])
        self.assertEqual(self.store.last_run()["title"], "Uno", "the open one, without its Markdown")
        self.session.queued(third, "first")
        self.assertEqual([r["id"] for r in self.session.snapshot()["queue"]], [third, second])
        self.session.queued(third, "remove")
        eng = self.start_engine()
        self.question("merge")
        self.session.merge()
        self.wait(lambda: self.store.last_run()["id"] == second and self.store.last_run()["status"] == "review", what="the second job")
        self.assertEqual(self.on_branch("a.txt"), "1")
        self.session.merge()
        self.assertEqual((self.repo / "b.txt").read_text(), "2")
        eng.end()

    def test_a_failed_plan_does_not_freeze_the_next_job(self):
        self.agents({"match": "You plan work.*malo", "reply": "nada"}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.session.start("malo", level="L2")
        self.start_engine()
        self.wait(lambda: self.store.last_run()["status"] == "failed")
        self.session.start("bueno", plan=plan(task("a")))
        self.session.ensure_supervisor()
        self.question("merge")

    def test_two_projects_never_use_an_account_beyond_its_limit(self):
        from flock.budget.quota import Quota
        here, there = Quota(self.session.config), Quota(self.session.config)
        self.addCleanup(here.close)
        self.addCleanup(there.close)
        slot = here.acquire("uno", 1, "web")
        self.assertIsNone(there.acquire("uno", 1, "api"))
        self.assertEqual(there.busy(), {"uno": 1})
        self.assertIsNotNone(there.acquire("dos", 1, "api"), "the other account is free")
        here.release(slot)
        self.assertIsNotNone(there.acquire("uno", 1, "api"))
        here._db.execute("INSERT INTO slots VALUES ('s-x', 'tres', 999999, 'muerto', ?)", (time.time() + 60,))
        self.assertNotIn("tres", here.busy(), "a supervisor that died frees its accounts")
        self.assertIsNotNone(here.acquire("tres", 1))
        mine = here.acquire("cuatro", 1)
        here._db.execute("DELETE FROM slots")
        here.renew({mine: "cuatro"})
        self.assertEqual(here.busy(), {"cuatro": 1}, "after the computer sleeps")

    def test_two_teams_at_work_take_turns_on_the_same_account(self):
        from flock.common import config
        from flock.control.session import Session
        config.update(paths.user_config(), {"accounts": {"uno": {"max_parallel": 1}, "dos": {"enabled": False}}})
        self.agents({"match": "Task: a", "write": {"a.txt": "1"}, "sleep": 3, "reply": reply()})
        spans, sessions = [], []
        for name in ("web", "api"):
            root = self.tmp / name
            root.mkdir()
            git.run(root, "init", "-q", "-b", "main")
            git.run(root, *git.identity(root), "commit", "--allow-empty", "-q", "-m", "x")
            s = Session(root)
            s.start("x", plan=plan(task("a")))
            s.ensure_supervisor()  # A real one, in its own process.
            sessions.append(s)
        try:
            for s in sessions:
                self.wait(lambda s=s: s.store.last_run()["status"] == "review", timeout=60, what="both jobs")
                t = s.store.one("SELECT ts, duration_s FROM turns WHERE kind='worker'")
                spans.append((t["ts"] - t["duration_s"], t["ts"]))
        finally:
            for s in sessions:
                s.stop()
                self.wait(lambda s=s: not s.store.supervisor_alive(), timeout=20)
                s.close()
        first, second = sorted(spans)
        self.assertGreaterEqual(second[0], first[1] - 0.3, "never both at once")

    def test_what_the_person_changes_is_used_without_restarting(self):
        from flock.common import config
        eng = self.start_engine_idle()
        config.update(paths.user_config(), {"limits": {"max_parallel": 7}})
        eng._reload()
        self.assertEqual(self.session.config["limits"]["max_parallel"], 7)
        paths.user_config().write_text("esto no es toml [", encoding="utf-8")
        eng._reload()
        self.assertEqual(self.session.config["limits"]["max_parallel"], 7, "a broken file changes nothing")

    def start_engine_idle(self):
        from flock.budget.quota import Quota
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        return engine.Engine(self.repo, self.session.config, self.store, quota)


if __name__ == "__main__":
    unittest.main()


class Size(TeamTest):
    """A small change does not go through everything, and the person has the last word."""
    settings = {"critic": {"mode": "final"}}

    @staticmethod
    def sized(kind="small", touches=("README.md",)):
        return {"match": "how much process", "reply": {"size": kind, "title": "Corregir el saludo", "why": "Es una palabra.", "kind": "docs", "touches": list(touches), "ignore": []}}

    def events(self, like):
        return self.store.one("SELECT COUNT(*) n FROM events WHERE text LIKE ?", like)["n"]

    def test_one_agent_no_plan_and_one_review(self):
        self.agents(self.sized(), {"match": "Task: cambio.*pon buenas", "write": {"README.md": "buenas\n"}, "reply": reply()},
                    {"match": "small change to something.*pon buenas.*buenas", "reply": {"verdict": "PASS", "summary": "hecho", "issues": []}})
        self.session.start("pon buenas en el README", level="L1")
        self.start_engine()
        self.question("merge")
        kinds = [r["kind"] for r in self.store.all("SELECT kind FROM turns ORDER BY id")]
        self.assertEqual(sorted(kinds), ["review", "size", "worker"])
        self.assertEqual(self.on_branch("README.md"), "buenas\n")

    def test_two_passes_at_most(self):
        no = {"verdict": "REVISE", "summary": "no", "issues": [{"severity": "P0", "file": None, "line": None, "rule": "done", "message": "falta la tilde", "fix_hint": None}]}
        self.agents(self.sized(), {"match": "small change to something", "reply": no}, {"match": "falta la tilde", "write": {"README.md": "dos\n"}, "reply": reply()},
                    {"match": "Task: cambio", "write": {"README.md": "uno\n"}, "reply": reply()})
        self.session.start("x", level="L1")
        self.start_engine()
        text = self.question("merge")["text"]
        self.assertIn("falta la tilde", text)
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='worker'")["n"], 2)

    def test_what_grows_stops_being_small(self):
        self.agents(self.sized(), {"match": "Task: cambio", "write": {f"n{i}.txt": "x\n" * 9 for i in range(6)}, "reply": reply()})
        self.session.start("x", level="L1")
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.events("Este cambio no era pequeño (6 archivos%"), 1)
        self.assertEqual(self.events("revisión final:%"), 1, "it gets the review of the big ones")

    def test_the_person_forces_it_before_and_after(self):
        self.agents(self.sized("full"), {"match": "Task: cambio", "write": {"README.md": "x\n" * 30}, "reply": reply()})
        self.session.start("x", level="L1", size="small")
        self.start_engine()
        self.question("merge")
        self.session.set_size("full")
        self.question("merge")
        self.assertEqual(self.events("revisión final:%"), 1)
        with self.assertRaises(ValueError):
            self.session.start("x", size="enorme")

    def test_when_nobody_can_measure_it_goes_the_long_way(self):
        self.agents({"match": "how much process", "fail": "boom"})
        self.session.start("x", level="L1")
        self.start_engine()
        self.question("plan")
        self.assertEqual(self.events("No he podido medir el cambio%"), 1)
        self.assertIsNone(self.store.meta(f"effort:{self.store.last_run()['id']}"), "nobody knows what kind of job it is")


class Effort(TeamTest):
    """What jobs like this one usually take, once there are enough of them."""

    def past(self, count, size="small", kind="docs", minutes=12.0, rounds=1, tokens=180_000):
        for n in range(count):
            self.store.meta(f"effort:{size}-{kind}-{minutes}-{n}", json.dumps(
                {"size": size, "kind": kind, "minutes": minutes, "rounds": rounds, "input": tokens - 1000, "cached": 0, "output": 1000}))

    def job(self, run_id):
        return json.loads(self.store.meta(f"effort:{run_id}") or "{}")

    def test_with_fewer_than_five_alike_it_says_nothing(self):
        self.past(4)
        self.past(9, kind="backend")
        self.assertEqual(effort.forecast(self.store, "small", "docs"), "")
        self.past(1, minutes=13.0)
        self.assertEqual(effort.forecast(self.store, "small", "docs"),
                         "Algo así suele tardar 12 minutos como cambio pequeño, 180k tokens y con una corrección (5 trabajos parecidos)")

    def test_the_other_size_is_said_too_and_only_the_last_twenty_count(self):
        self.past(30, minutes=500.0)
        self.past(20, minutes=0.2, rounds=0)
        self.past(5, size="full", minutes=100.0, rounds=3, tokens=2_000_000)
        self.assertEqual(effort.forecast(self.store, "small", "docs"),
                         "Algo así suele tardar menos de un minuto como cambio pequeño, 180k tokens y sin correcciones (20 trabajos parecidos); "
                         "1h 40m con el proceso completo, 2.0M tokens y con 3 correcciones (5 trabajos parecidos)")

    def test_waiting_does_not_count_and_what_overlaps_counts_once(self):
        effort.begin(self.store, "r", "full", "docs")
        for start, end in ((0, 60), (30, 120), (4000, 4060), (5000, None)):
            self.store.insert("chats", run_id="r", started_at=start, ended_at=end)
        self.store.insert("gates", ts=150, run_id="r", gate="verify", verdict="PASS", result={"duration_s": 40})
        effort.finish(self.store, "r")
        self.assertEqual(self.job("r")["minutes"], 3.5)

    def test_a_job_is_forecast_when_it_starts_and_kept_when_it_ends(self):
        self.past(5)
        self.agents(Size.sized(), {"match": "Task: cambio", "write": {"README.md": "buenas\n"}, "reply": reply()})
        run_id = self.session.start("x", level="L1")
        self.start_engine()
        self.question("merge")
        self.assertEqual(len([e for e in self.events("size") if e.startswith("Algo así suele tardar 12 minutos")]), 1)
        job = self.job(run_id)
        self.assertEqual((job["size"], job["kind"], job["rounds"]), ("small", "docs", 0))
        spent = self.store.spent(run_id)
        self.assertEqual((job["input"], job["output"]), (spent["input"], spent["output"]))
        self.session.set_size("full")  # Another look at finished work is not what it took.
        self.assertEqual(self.job(run_id), job)

    def test_one_that_grew_counts_as_what_it_looked_like(self):
        self.agents(Size.sized(), {"match": "Task: cambio", "write": {f"n{i}.txt": "x\n" * 9 for i in range(6)}, "reply": reply()})
        run_id = self.session.start("x", level="L1")
        self.start_engine()
        self.question("merge")
        self.assertEqual(sizes.read(self.store, run_id)["size"], "full")
        self.assertEqual(self.job(run_id)["size"], "small")
        self.assertIn("minutes", self.job(run_id))

    def test_what_changes_size_half_way_is_not_kept(self):
        run_id = self.session.start("x", level="L1")
        effort.begin(self.store, run_id, "full", "docs")
        self.session.set_size("small")
        effort.finish(self.store, run_id)
        self.assertEqual(self.job(run_id), {})


class Update(TeamTest):
    def test_after_an_update_what_is_running_ends_and_nothing_starts_with_the_old_code(self):
        from unittest import mock
        self.agents({"match": "Task: a", "sleep": 9, "write": {"a.txt": "1"}, "reply": reply()}, {"match": "Task: b", "write": {"b.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a"), task("b", after=["a"])))  # It takes up to six seconds to see that there is an update.
        eng = self.start_engine()
        self.wait(lambda: self.status("a") == "running")
        with mock.patch("flock.common.paths.code_stamp", return_value="another"):
            self.wait(lambda: eng.outdated, timeout=15)
            self.wait(lambda: not self.store.supervisor_alive(), timeout=30)
        self.assertNotEqual(self.status("a"), "running")
        self.assertEqual(self.store.find_task(self.store.last_run()["id"], "b")["started_at"], None)
        self.start_engine()  # The new one goes on from there.
        self.question("merge")
        self.assertEqual(self.on_branch("b.txt"), "1")
