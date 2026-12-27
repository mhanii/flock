"""What a reviewer is told, and where what it finds goes."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from flock.common import gate, git, paths
from flock.control import engine
from flock.verify import review
from tests.helpers import TeamTest, plan, reply, task

BODY = "".join(f"x{n} = {n}\n" for n in range(30))
FINE = {"verdict": "PASS", "summary": "bien", "issues": []}


def issue(message, file=None, severity="P1") -> dict:
    return {"severity": severity, "file": file, "line": None, "rule": "bug", "message": message, "fix_hint": None}


def revise(*issues) -> dict:
    return {"verdict": "REVISE", "summary": "no", "issues": list(issues)}


class Told(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        git.run(self.root, "init", "-q", "-b", "main")
        for name in ("a.py", "z.py"):
            (self.root / name).write_text("old\n" * 5)
        git.commit_all(self.root, "inicio")

    def test_what_is_not_shown_is_said(self):
        (self.root / "a.py").write_text("new\n" * 500)
        (self.root / "b.py").write_text("b\n")
        (self.root / "z.py").unlink()
        (self.root / "logo.svg").write_text("<svg/>")
        (self.root / "data.csv").write_text("1\n" * 150_000)
        text, _ = review.code_prompt(self.root, "HEAD", "x", [], most=1000)
        self.assertIn("Cut from the diff, to read in your folder: a.py, b.py\n", text)
        self.assertIn("Cut from the diff, deleted: z.py\n", text)
        self.assertIn("too large: data.csv\n", text)
        self.assertIn("Also changed, not shown: logo.svg", text)

    def test_a_diff_that_fits_needs_no_explanation(self):
        (self.root / "a.py").write_text("new\n")
        text, _ = review.code_prompt(self.root, "HEAD", "x", [])
        self.assertTrue(text.rstrip().endswith("+new"), text[-200:])

    def test_a_file_has_the_name_that_the_project_gives_it(self):
        files = ["__init__.py", "src/app/main.py", "src/util.py", "lib/util.py"]
        for said, real in (("./src/util.py", "src/util.py"), ("/tmp/flock-review-x/src/app/main.py", "src/app/main.py"), ("b/lib/util.py", "lib/util.py"),
                           ("C:\\Temp\\flock-review-x\\src\\util.py", "src/util.py"), ("main.py", "src/app/main.py"), ("util.py", "util.py"),
                           ("other/__init__.py", "other/__init__.py"), ("screenshot-2.png", "0_home_mobile.png"), (None, None)):
            found = [issue("x", said)]
            review.place(found, files, ["/x/0_home_desktop.png", "/x/0_home_mobile.png"])
            self.assertEqual(found[0]["file"], real, said)

    def test_pictures_have_names(self):
        for text in (review.visual_prompt("R", "g", "", "", ["0_home_mobile"]), review.blind_prompt("R", "g", [], ["fresh_admired_1"])):
            self.assertRegex(text, r"- screenshot-1: (0_home_mobile|fresh_admired_1)")


class Sent(TeamTest):
    def setUp(self):
        super().setUp()
        self.prompts, real = [], engine.invoke.invoke

        def spy(tool, turn, **more):
            self.prompts.append(turn.prompt)
            return real(tool, turn, **more)
        patch = mock.patch.object(engine.invoke, "invoke", spy)
        patch.start()
        self.addCleanup(patch.stop)

    def reviews(self) -> list[str]:
        return [p for p in self.prompts if p.startswith("You review a change")]

    def two(self, *issues) -> None:
        self.session.config["critic"]["mode"] = "final"
        self.agents({"match": "You review a change", "times": 1, "reply": revise(*issues)}, {"match": "You review a change", "reply": FINE},
                    {"match": "Task: a \\(continued", "write": {"src/a.py": BODY + "y = 1\n"}, "reply": reply(summary="corregido")},
                    {"match": "Task: a", "write": {"src/a.py": BODY}, "reply": reply()}, {"match": "Task: b", "write": {"b.py": "1\n"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["src/a.py"]), task("b", scope=["b.py"])))
        self.start_engine()
        self.question("merge")

    def test_a_path_of_the_copy_still_finds_its_author(self):
        self.two(issue("no define y", "/tmp/flock-review-1/src/a.py"))
        self.assertEqual(len(self.store.tasks(self.store.last_run()["id"])), 2, "nobody new was needed")

    def test_a_detail_without_a_file_does_not_take_the_rest_from_its_author(self):
        self.two(issue("no define y", "src/a.py"), issue("el tono", severity="P2"))
        self.assertEqual(len(self.store.tasks(self.store.last_run()["id"])), 2, "nobody new was needed")

    def test_the_second_look_knows_what_the_first_one_asked(self):
        self.two(issue("no define y", "src/a.py"))
        first, second = self.reviews()
        self.assertNotIn("The last review asked", first)
        self.assertRegex(second, r"(?s)corregido.*The last review asked.*no define y")

    def test_the_review_of_a_task_hears_its_author(self):
        """The rules accept a placeholder if the notes say so, and a rejected finding if they say why."""
        self.session.config["critic"]["mode"] = "task"
        self.agents({"match": "You review a change", "times": 1, "reply": revise(issue("no define y", "a.py"))}, {"match": "You review a change", "reply": FINE},
                    {"match": "Task: a \\(continued", "write": {"a.py": "x = 2\n"}, "reply": reply(summary="y viene de fuera")},
                    {"match": "Task: a", "write": {"a.py": "x = 1\n"}, "reply": reply(summary="el teléfono es de ejemplo")})
        self.session.start("x", plan=plan(task("a")))
        self.start_engine()
        self.question("merge")
        first, second = self.reviews()
        self.assertIn("- el teléfono es de ejemplo", first)
        self.assertRegex(second, r"(?s)y viene de fuera.*The last review asked.*no define y")

    def test_a_stranger_who_did_not_answer_saw_nothing(self):
        folder = paths.user_home() / "packs" / "eyes"
        folder.mkdir(parents=True)
        (folder / "shot.py").write_text("import json, pathlib, sys\nout = pathlib.Path(sys.argv[1]) / 'page.png'\nout.write_bytes(b'x')\n"
                                        "print(json.dumps({**json.loads(sys.argv[2]), 'evidence_paths': [str(out)]}))\n", encoding="utf-8")
        (folder / "who.md").write_text("WHO ARE YOU", encoding="utf-8")
        (folder / "judge.md").write_text("JUDGE", encoding="utf-8")
        llm = [{"id": "eyes:who", "stage": "llm", "rubric": "who.md", "images_from": "eyes:shot", "witness": True},
               {"id": "eyes:judge", "stage": "llm", "rubric": "judge.md", "images_from": "eyes:shot", "blind": True}]
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "eyes", "version": "1", "title": "Eyes", "description": "x", "applies_to": ["**/*.html"], "default_variant": "all",
            "variants": {"all": {"title": "All", "gates": ["eyes:shot", "eyes:who", "eyes:judge"]}},
            "gates": [{"id": "eyes:shot", "stage": "runtime", "command": ["{python}", "{pack}/shot.py", "{artifacts}", json.dumps(gate.result("eyes:shot", "PASS"))]},
                      *llm]}), encoding="utf-8")
        self.session.config["packs"], self.session.config["critic"]["mode"] = {"eyes": True}, "final"
        self.agents({"match": "WHO ARE YOU", "reply": "nothing that can be read"}, {"match": "JUDGE|You review|without a review", "reply": FINE},
                    {"match": "Task: a", "write": {"a.html": "<p>a</p>"}, "reply": reply()})
        with mock.patch.object(engine.review, "INSIST", "WHO ARE YOU"):
            self.session.start("x", plan=plan(task("a", scope=["a.html"], packs=["eyes"])))
            self.start_engine()
            self.question("merge")
        judge = next(p for p in self.prompts if p.startswith("JUDGE"))
        self.assertNotIn("told nothing", judge)
        self.assertIn("- screenshot-1: page", judge)

    def test_a_small_change_with_nothing_before_does_not_ask_to_compare(self):
        self.assertIn('With only "after"', review.small_prompt("x", "", ["after, page"]))


if __name__ == "__main__":
    unittest.main()
