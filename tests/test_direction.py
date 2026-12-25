"""The direction of a pack: a model proposes, code checks, a person chooses, and the work goes on if anything fails."""
from __future__ import annotations

import json

from flock.common import git, paths
from tests.helpers import TeamTest, plan, reply, task

# A pack that knows nothing about design: the core must not either.
SCRIPT = """import json, pathlib, sys
step, workspace, answer, choice, note, drafts = sys.argv[1:7]
if step == "brief":
    print("" if pathlib.Path(workspace, "CHOICE.md").exists() else json.dumps({"text": "SHELF", "images": []}))
elif step == "check":
    names = json.loads(pathlib.Path(answer).read_text(encoding="utf-8"))["names"]
    if "bad" in names:
        sys.exit("- bad is not allowed")
    print(json.dumps({"text": "Elige", "options": [f"{n}. {x}" for n, x in enumerate(names, 1)], "recommended": 2,
                      "drafts": [{"option": n, "text": f"SKETCH {names[n - 1]}"} for n in (2, 3)]}))
elif step == "show":
    print("Mira " + " ".join(json.loads(f.read_text(encoding="utf-8"))["html"] for f in sorted(pathlib.Path(drafts).glob("*.json"))))
elif step == "apply":
    names = json.loads(pathlib.Path(answer).read_text(encoding="utf-8"))["names"]
    pathlib.Path(workspace, "CHOICE.md").write_text(names[int(choice) - 1] + note)
elif step == "prepare" and not pathlib.Path(workspace, "CHOICE.md").exists():
    pathlib.Path(workspace, "CHOICE.md").write_text("automatic")
"""


class Direction(TeamTest):
    settings = {"packs": {"taste": True}}
    ASK = "You propose names"
    DRAW = "You draw a sketch"
    drafts = False

    def agents(self, *rules):
        folder = paths.user_home() / "packs" / "taste"
        folder.mkdir(parents=True, exist_ok=True)

        def argv(step):
            return ["{python}", "{pack}/taste.py", step, "{workspace}", "{answer_file}", "{choice}", "{note}", "{drafts}"]
        (folder / "taste.py").write_text(SCRIPT, encoding="utf-8")
        (folder / "ask.md").write_text(self.ASK, encoding="utf-8")
        (folder / "draw.md").write_text(self.DRAW, encoding="utf-8")
        (folder / "sketch.json").write_text(json.dumps({"type": "object", "required": ["html"]}), encoding="utf-8")
        draft = {"draft": {"prompt": "draw.md", "schema": "sketch.json", "show": argv("show")}} if self.drafts else {}
        (folder / "names.json").write_text(json.dumps({"type": "object", "required": ["names"]}), encoding="utf-8")
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "taste", "version": "1", "title": "Taste", "description": "x", "applies_to": ["**/*.html"],
            "default_variant": "all", "variants": {"all": {"title": "All", "gates": []}}, "gates": [],
            "protected_files": ["CHOICE.md"], "hooks": {"prepare": argv("prepare")},
            "direction": {"work": "frontend", "prompt": "ask.md", "schema": "names.json", **draft, **{s: argv(s) for s in ("brief", "check", "apply")}}}),
            encoding="utf-8")
        super().agents(*rules)

    def work(self, level):
        self.session.start("una web", level=level, plan=plan(task("web", scope=["a.html"]), task("api", scope=["api.py"])))
        if level == "L1":
            self.start_engine()
            if any(q["kind"] == "plan" for q in self.session_questions()):
                self.session.answer("ok")
        else:
            self.start_engine()

    def session_questions(self):
        from flock.control import mail
        return mail.open_questions(self.store)

    BUILD = ({"match": "Task: web", "write": {"a.html": "x"}, "reply": reply()}, {"match": "Task: api", "write": {"api.py": "x = 1"}, "reply": reply()})

    def test_the_person_chooses_and_other_tasks_do_not_wait(self):
        self.agents({"match": self.ASK + ".*una web.*SHELF", "reply": {"names": ["uno", "dos", "tres"]}}, *self.BUILD)
        self.work("L1")
        question = self.question("direction")
        self.assertEqual(question["options"], ["1. uno", "2. dos", "3. tres"])
        self.wait(lambda: self.status("api") == "done", what="api done")
        self.assertEqual(self.status("web"), "ready")
        self.session.answer("3", question["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "tres")

    def test_it_is_asked_while_the_task_still_waits_for_another(self):
        self.agents({"match": self.ASK, "reply": {"names": ["uno", "dos", "tres"]}}, {**self.BUILD[1], "sleep": 6}, self.BUILD[0])
        self.session.start("una web", level="L1", plan=plan(task("api", scope=["api.py"]), task("web", scope=["a.html"], after=["api"])))
        self.start_engine()
        if any(q["kind"] == "plan" for q in self.session_questions()):
            self.session.answer("ok")
        self.session.answer("1", self.question("direction")["id"])
        self.assertEqual(self.status("api"), "running")
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "uno")

    def test_a_choice_can_carry_a_note(self):
        self.agents({"match": self.ASK, "reply": {"names": ["uno", "dos", "tres"]}}, *self.BUILD)
        self.work("L1")
        self.session.answer("3, nombre Faro", self.question("direction")["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "tresnombre Faro")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='direction'")["n"], 1, "no second proposal")

    def test_notes_go_back_to_the_director(self):
        self.agents({"match": "The person answered:\nmás alegre", "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": self.ASK, "reply": {"names": ["uno", "dos", "tres"]}}, *self.BUILD)
        self.work("L1")
        first = self.question("direction")
        self.session.answer("más alegre", first["id"])
        second = self.wait(lambda: next((q for q in self.session_questions() if q["kind"] == "direction" and q["id"] != first["id"]), None))
        self.session.answer("ok", second["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "mar", "ok means the recommended one")

    def test_without_a_person_a_bad_answer_is_repaired_once(self):
        self.agents({"match": "was rejected.*bad is not allowed", "reply": {"names": ["uno", "dos", "tres"]}},
                    {"match": self.ASK, "reply": {"names": ["bad"]}}, *self.BUILD)
        self.work("L2")
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "dos")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='direction'")["n"], 2)

    def test_a_useless_director_does_not_stop_the_work(self):
        self.agents({"match": self.ASK, "reply": {"names": ["bad"]}}, *self.BUILD)
        self.work("L2")
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "automatic")

    def test_an_existing_choice_is_respected_without_asking(self):
        (self.repo / "CHOICE.md").write_text("mine")
        git.commit_all(self.repo, "own choice")
        self.agents(*self.BUILD)
        self.work("L1")
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "mine")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='direction'")["n"], 0)

    NAMES = {"match": ASK, "reply": {"names": ["uno", "dos", "tres"]}}

    def test_the_person_sees_two_sketches_before_choosing(self):
        self.drafts = True
        self.agents({"match": self.DRAW + "(?s:.*)una web(?s:.*)SKETCH dos", "reply": {"html": "boceto-dos"}},
                    {"match": self.DRAW + "(?s:.*)SKETCH tres", "reply": {"html": "boceto-tres"}}, self.NAMES, *self.BUILD)
        self.work("L1")
        question = self.question("direction")
        self.assertEqual(question["text"], "Elige\n\nMira boceto-dos boceto-tres")
        self.assertEqual(len(question["options"]), 3, "the third can still be chosen")
        self.session.answer("3", question["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "tres")

    def test_one_failed_sketch_does_not_hide_the_other(self):
        self.drafts = True
        self.agents({"match": self.DRAW + "(?s:.*)SKETCH dos", "reply": ""},
                    {"match": self.DRAW, "reply": {"html": "boceto-tres"}}, self.NAMES, *self.BUILD)
        self.work("L1")
        self.assertEqual(self.question("direction")["text"], "Elige\n\nMira boceto-tres")

    def test_new_notes_bring_new_sketches(self):
        """The sketches of a rejected proposal must not appear under the new names."""
        self.drafts = True
        self.agents({"match": "The person answered:\nmás alegre", "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": self.DRAW + "(?s:.*)SKETCH (dos|tres)", "reply": {"html": "viejo"}},
                    {"match": self.DRAW + "(?s:.*)SKETCH mar", "reply": {"html": "boceto-mar"}},
                    {"match": self.DRAW, "reply": ""}, self.NAMES, *self.BUILD)
        self.work("L1")
        first = self.question("direction")
        self.session.answer("más alegre", first["id"])
        second = self.wait(lambda: next((q for q in self.session_questions() if q["kind"] == "direction" and q["id"] != first["id"]), None))
        self.assertEqual(second["text"], "Elige\n\nMira boceto-mar")

    def test_without_a_person_nobody_pays_for_sketches(self):
        self.drafts = True
        self.agents(self.NAMES, *self.BUILD)
        self.work("L2")
        self.question("merge")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='draft'")["n"], 0)
