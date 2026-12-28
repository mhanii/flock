"""The direction of a pack: a model proposes, code checks, a person chooses, and the work goes on if anything fails."""
from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest

from flock.common import git, io, paths
from tests.helpers import TeamTest, plan, reply, task

# A pack that knows nothing about design: the core must not either.
SCRIPT = """import json, pathlib, sys
step, workspace, answer, choice, note = sys.argv[1:6]
note = pathlib.Path(note).read_text(encoding="utf-8") if pathlib.Path(note).is_file() else ""
if step == "brief":
    print("" if pathlib.Path(workspace, "CHOICE.md").exists() else json.dumps({"text": "SHELF", "images": []}))
elif step == "check":
    names = json.loads(pathlib.Path(answer).read_text(encoding="utf-8"))["names"]
    if "bad" in names:
        sys.exit("- bad is not allowed")
    print(json.dumps({"text": "Elige", "options": [f"{n}. {x}" for n, x in enumerate(names, 1)], "recommended": 2}))
elif step == "prototype":
    if (pathlib.Path(__file__).parent / "broken").exists():
        sys.exit("the shelf is locked")
    names = json.loads(pathlib.Path(answer).read_text(encoding="utf-8"))["names"]
    pieces = []
    for n in ([int(choice)] if int(choice) else [1, 3]):
        folder = pathlib.Path(answer).parent / f"p{n}"
        folder.mkdir(exist_ok=True)
        pieces.append({"choice": n, "folder": str(folder), "prompt": f"{'TINY' if sys.argv[7] == 'small' else 'SMALL'} {names[n - 1]} {note}", "open": "index.html", "aside": ["old"]})
    print(json.dumps({"pieces": pieces if names[0] == "sol" else []}))
elif step == "prototype_check":
    views = pathlib.Path(sys.argv[9])
    pathlib.Path(workspace, "old").mkdir(exist_ok=True)
    pathlib.Path(workspace, "old", "views.txt").write_text(views.read_text() if views.is_file() else "none")
    text = pathlib.Path(workspace, "index.html").read_text()
    if "rough" in text:
        sys.exit("- it is rough")
    if "slow" in text and "slow" not in sys.argv[8].split(","):
        sys.exit("- it is slow")
elif step == "apply":
    names = json.loads(pathlib.Path(answer).read_text(encoding="utf-8"))["names"]
    pathlib.Path(workspace, "CHOICE.md").write_text(names[int(choice) - 1] + note + (pathlib.Path(sys.argv[6], "index.html").read_text() if sys.argv[6:] and sys.argv[6] else ""))
elif step == "prepare" and not pathlib.Path(workspace, "CHOICE.md").exists():
    pathlib.Path(workspace, "CHOICE.md").write_text("automatic")
"""


class Direction(TeamTest):
    settings = {"packs": {"taste": True}}
    ASK = "You propose names"
    GATES: list = []
    JUDGED: dict = {}


    def agents(self, *rules):
        folder = paths.user_home() / "packs" / "taste"
        folder.mkdir(parents=True, exist_ok=True)

        def argv(step):
            return ["{python}", "{pack}/taste.py", step, "{workspace}", "{answer_file}", "{choice}", "{note_file}", "{prototype}", "{size}", "{ignore}", "{views_file}"]
        (folder / "taste.py").write_text(SCRIPT, encoding="utf-8")
        (folder / "ask.md").write_text(self.ASK, encoding="utf-8")
        (folder / "names.json").write_text(json.dumps({"type": "object", "required": ["names"]}), encoding="utf-8")
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "taste", "version": "1", "title": "Taste", "description": "x", "applies_to": ["**/*.html"],
            "compare": ["page*"], "optional_rules": {"slow": "how fast it is"},
            "default_variant": "all", "variants": {"all": {"title": "All", "gates": []}}, "gates": self.GATES,
            "protected_files": ["CHOICE.md"], "hooks": {"prepare": argv("prepare")},
            "direction": {"work": "frontend", "prompt": "ask.md", "schema": "names.json", **self.JUDGED, **{s: argv(s) for s in ("brief", "check", "apply", "prototype", "prototype_check")}}}),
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

    def test_the_person_tries_two_of_them_before_choosing(self):
        self.agents({"match": self.ASK, "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": "opened. Fix only this.*it is rough", "write": {"index.html": " fine"}, "reply": reply(summary="Corregido un margen")},
                    {"match": "SMALL sol", "write": {"index.html": " rough"}, "reply": reply(summary="Mueve el ratón")},
                    {"match": "SMALL luz", "write": {"index.html": " bright"}, "reply": reply()}, *self.BUILD)
        self.work("L1")
        question = self.question("direction")
        self.assertEqual(question["options"], ["1. sol", "3. luz"])
        self.assertIn("p1/index.html", question["text"])
        self.assertIn("Mueve el ratón", question["text"])
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='prototype'")["n"], 3, "the rough one is corrected")
        self.session.answer("1", question["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "sol fine", "the chosen one goes with the decision")

    def test_the_chosen_prototype_improves_until_the_person_is_happy(self):
        """Their words arrive whole, and they see it again each time. Another option can still be chosen."""
        long = "me gustan los colores del segundo pero " + "que se mueva como el primero, " * 1500
        self.agents({"match": self.ASK, "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": "SMALL luz.*más brillo.*y más grande", "write": {"index.html": " v3"}, "reply": reply(summary="Tercera")},
                    {"match": "SMALL luz " + long.strip() + ".*más brillo", "write": {"index.html": " v2"}, "reply": reply(summary="Segunda")},
                    {"match": "SMALL", "write": {"index.html": " v1"}, "reply": reply()}, *self.BUILD)
        self.work("L1")
        first = self.question("direction")
        self.session.answer(f"3, {long} y más brillo", first["id"])
        second = self.wait(lambda: next((q for q in self.session_questions() if q["kind"] == "direction" and q["id"] != first["id"]), None))
        self.assertIn("Segunda", second["text"])
        self.assertIn("1. sol", second["text"])
        self.session.answer("y más grande", second["id"])  # No number: they mean the one they have just seen.
        third = self.wait(lambda: next((q for q in self.session_questions() if q["kind"] == "direction" and q["id"] not in (first["id"], second["id"])), None))
        self.assertIn("Tercera", third["text"])
        self.session.answer("vale, perfecto", third["id"])
        self.question("merge")
        self.assertTrue(self.on_branch("CHOICE.md").startswith("luz" + long.strip()))
        self.assertTrue(self.on_branch("CHOICE.md").endswith("y más grande v3"))

    def test_a_number_means_the_option_that_carries_it(self):
        from flock.control.direction import _chosen
        options = ["1. Pliego Topográfico", "2. Observatorio de Campos", "3. Lámina de Campo"]
        for text, expected in (("3", (3, "")), ("2, con más luz", (2, "con más luz")), ("Observatorio de campos", (2, "")), ("otra cosa", (0, "")),
                               ("me quedo con el observatorio de campos, más vivo", (2, "me quedo con el observatorio de campos, más vivo")),
                               ("entre Pliego topográfico y Lámina de campo no sé", (0, ""))):
            self.assertEqual(_chosen(options, text), expected, text)
        self.agents({"match": self.ASK, "reply": {"names": ["sol", "mar", "luz"]}}, {"match": "SMALL", "write": {"index.html": " x"}, "reply": reply()}, *self.BUILD)
        self.work("L1")
        question = self.question("direction")
        self.assertEqual(question["options"], ["1. sol", "3. luz"])
        self.session.answer("3", question["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "luz x", "the third option, not the third place of a list of two")

    def test_a_prototype_that_fails_is_left_out(self):
        self.agents({"match": self.ASK, "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": "SMALL luz", "write": {"index.html": " bright"}, "reply": reply()},
                    {"match": "SMALL sol", "fail": "boom"}, *self.BUILD)
        self.work("L1")
        question = self.question("direction")
        self.assertEqual(question["options"], ["3. luz"])
        self.session.answer("ok", question["id"])
        self.question("merge")
        self.assertEqual(self.on_branch("CHOICE.md"), "luz bright")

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

    def test_what_they_say_meanwhile_is_heard_at_once(self):
        """They said "another function" while the agent was still busy with the previous request."""
        self.agents({"match": self.ASK, "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": "SMALL luz.*más brillo.*sin rayos", "write": {"index.html": " both"}, "reply": reply(summary="Las dos cosas")},
                    {"match": "SMALL luz.*más brillo", "sleep": 60, "reply": reply()},
                    {"match": "SMALL", "write": {"index.html": " v1"}, "reply": reply()}, *self.BUILD)
        self.work("L1")
        first = self.question("direction")
        self.session.answer("3, más brillo", first["id"])
        self.wait(lambda: self.store.one("SELECT 1 x FROM events WHERE text LIKE 'Mejorando%'"))
        time.sleep(1.5)
        self.session.answer("y sin rayos")
        second = self.wait(lambda: next((q for q in self.session_questions() if q["kind"] == "direction" and q["id"] != first["id"]), None), timeout=30)
        self.assertIn("Las dos cosas", second["text"])
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM events WHERE text LIKE 'Mejorando%'")["n"], 2, "once per answer")
        with self.assertRaises(ValueError):
            self.session.answer("ya no hay nadie escuchando", "m-nada")


    def test_a_stranger_speaks_and_the_author_corrects_before_the_person_sees_it(self):
        self.GATES = [{"id": "taste:stranger", "stage": "llm", "rubric": "who.md", "images_from": "taste:shot", "images": "bare*", "witness": True},
                      {"id": "taste:fresh", "stage": "llm", "rubric": "judge.md", "images_from": "taste:shot", "images": "page*", "blind": True}]
        self.JUDGED = {"prototype_pictures": "shots", "prototype_reviews": ["taste:stranger", "taste:fresh"]}
        fine = {"verdict": "PASS", "summary": "bien", "issues": []}
        shot = {"shots/bare_1.png": "x", "shots/page_1.png": "x"}
        self.agents({"match": "WHO ARE YOU", "reply": {**fine, "summary": "1: a map (90%)"}},
                    {"match": "JUDGE.*una web.*told nothing.*1: a map", "times": 1, "reply": {"verdict": "REVISE", "summary": "no", "issues": [
                        {"severity": "P0", "file": None, "line": None, "rule": "subject", "message": "they saw a map", "fix_hint": "draw neurons"}]}},
                    {"match": "JUDGE", "reply": fine},
                    {"match": self.ASK + ".*una web", "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": "they saw a map.*draw neurons", "write": {"index.html": " neurons", **shot}, "reply": reply()},
                    {"match": "SMALL", "write": {"index.html": " hills", **shot}, "reply": reply()}, *self.BUILD)
        for name, text in (("who.md", "WHO ARE YOU"), ("judge.md", "JUDGE")):
            (paths.user_home() / "packs" / "taste" / name).write_text(text, encoding="utf-8")
        self.session.config["critic"]["mode"] = "final"
        self.work("L1")
        question = self.question("direction")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM events WHERE text LIKE '%taste:fresh: FAIL%'")["n"], 1)
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM turns WHERE kind='prototype'")["n"], 3, "one of the two went back to its author")
        self.assertNotIn("aún le ve", question["text"], "what was corrected is not told as pending")
        made = [json.loads(self.store.meta(f"direction:{self.store.last_run()['id']}"))["prototypes"][n] for n in ("1", "3")]
        self.assertEqual(sorted(Path(m, "index.html").read_text() for m in made), [" hills", " neurons"])

    # ------------------------------------------------------------ small changes and several tries
    FINE = {"verdict": "PASS", "summary": "bien", "issues": []}

    def refining(self, *rules, judged=False, taste=()):
        """A prototype that the person has already tried, ready to be asked for more."""
        if judged:
            self.GATES = [{"id": "taste:fresh", "stage": "llm", "rubric": "judge.md", "images_from": "taste:shot", "images": "page*", "blind": True, "taste": list(taste)}]
            self.JUDGED = {"prototype_pictures": "shots", "prototype_reviews": ["taste:fresh"]}
            self.session.config["critic"]["mode"] = "final"
        shot = {"shots/page_1.png": "x"}
        self.agents(*rules, {"match": "JUDGE|small change to something", "reply": self.FINE}, {"match": self.ASK, "reply": {"names": ["sol", "mar", "luz"]}},
                    {"match": "SMALL", "write": {"index.html": "v1", **shot}, "reply": reply()}, *self.BUILD)
        (paths.user_home() / "packs" / "taste" / "judge.md").write_text("JUDGE", encoding="utf-8")
        self.work("L1")
        return self.question("direction")

    def next_question(self, before):
        return self.wait(lambda: next((q for q in self.session_questions() if q["kind"] == "direction" and q["id"] != before["id"]), None), timeout=40)

    def size(self, kind, **more):
        return {"match": "how much process", "reply": {"size": kind, "title": "Mover el sol", "why": "Solo se mueve.", "kind": "frontend", "touches": [], "ignore": [], **more}}

    def events(self, like):
        return self.store.one("SELECT COUNT(*) n FROM events WHERE text LIKE ?", like)["n"]

    def test_a_small_change_goes_to_one_agent_and_one_comparison(self):
        first = self.refining(self.size("small"), {"match": "TINY sol muévelo", "write": {"index.html": "v2", "shots/page_1.png": "y"}, "reply": reply(summary="Movido")}, judged=True)
        self.session.answer("1, muévelo a la derecha", first["id"])
        second = self.next_question(first)
        self.assertIn("Movido", second["text"])
        self.assertEqual(self.events("Lo trato como cambio pequeño%flk size full%"), 1)
        self.assertEqual(self.events("%, cambio: PASS%"), 1)
        self.assertEqual(self.events("%, taste:fresh:%"), 2, "only the two of the beginning")

    def test_a_small_change_that_does_not_come_out_is_told_after_two_passes(self):
        no = {"verdict": "REVISE", "summary": "no", "issues": [{"severity": "P0", "file": None, "line": None, "rule": "done", "message": "sigue a la izquierda", "fix_hint": None}]}
        first = self.refining(self.size("small"), {"match": "small change to something", "reply": no},
                              {"match": "Somebody who has not made it|sigue a la izquierda", "write": {"index.html": "v3"}, "reply": reply()},
                              {"match": "TINY sol muévelo", "write": {"index.html": "v2", "shots/page_1.png": "y"}, "reply": reply()}, judged=True)
        self.session.answer("1, muévelo", first["id"])
        second = self.next_question(first)
        self.assertEqual(self.events("%, cambio: FAIL%"), 2)
        self.assertIn("sigue a la izquierda", second["text"])
        self.assertIn("flk size full", second["text"])

    def test_the_person_decides_that_it_was_not_small(self):
        first = self.refining(self.size("small"), {"match": "TINY sol", "write": {"index.html": "v2", "shots/page_1.png": "y"}, "reply": reply()},
                              {"match": "SMALL sol cámbialo", "write": {"index.html": "v3", "shots/page_1.png": "z"}, "reply": reply(summary="Entero")}, judged=True)
        self.session.answer("1, cámbialo", first["id"])
        second = self.next_question(first)
        self.session.set_size("full")
        self.assertIn("Entero", self.next_question(second)["text"])

    def test_what_they_ask_to_ignore_sends_nothing_back(self):
        first = self.refining(self.size("full", ignore=["slow", "invented"]), {"match": "SMALL sol ignora", "write": {"index.html": "slow"}, "reply": reply()})
        self.session.answer("1, ignora la velocidad", first["id"])
        self.next_question(first)
        self.assertEqual(self.events("%it is slow%"), 0)
        self.assertEqual(self.events("No se tendrá en cuenta%how fast it is%"), 1)
        from flock.control import size
        self.assertEqual(size.ignored(self.store, self.store.last_run()["id"]), {"slow"}, "only what the pack allows")

    def test_a_check_that_repeats_itself_stops_blocking_and_is_told(self):
        first = self.refining(self.size("full"), {"match": "SMALL sol más|opened. Fix only this", "write": {"index.html": "slow"}, "reply": reply()})
        self.session.answer("1, más", first["id"])
        text = self.next_question(first)["text"]
        self.assertIn("puede equivocarse", text)
        self.assertIn("it is slow", text)
        self.assertEqual(self.events("%vuelta%it is slow%"), 2, "once, and once more after the correction")

    def test_the_best_version_is_shown_and_not_the_last(self):
        def no(n):
            return {"verdict": "REVISE", "summary": "no", "issues": [
                {"severity": "P0", "file": None, "line": None, "rule": "x", "message": f"fallo {i} de {n}", "fix_hint": None} for i in range(n)]}
        first = self.refining(self.size("full"), {"match": "JUDGE.*más", "times": 1, "reply": no(1)}, {"match": "JUDGE.*más", "times": 1, "reply": no(3)},
                              {"match": "fallo 0 de 1", "write": {"index.html": "worse"}, "reply": reply()},
                              {"match": "SMALL sol más", "write": {"index.html": "better"}, "reply": reply()}, judged=True)
        self.session.answer("1, más", first["id"])
        text = self.next_question(first)["text"]
        self.assertIn("fallo 0 de 1", text)
        state = json.loads(self.store.meta(f"direction:{self.store.last_run()['id']}"))
        self.assertEqual(Path(state["prototypes"]["1"], "index.html").read_text(), "better")

    def test_why_it_could_not_be_improved_is_told(self):
        first = self.refining(self.size("full"))
        (paths.user_home() / "packs" / "taste" / "broken").write_text("x")
        self.session.answer("1, más", first["id"])
        second = self.next_question(first)
        self.assertIn("the shelf is locked", second["text"])
        (paths.user_home() / "packs" / "taste" / "broken").unlink()
        self.session.answer("1", second["id"])  # "otra vez", the first option
        self.assertIn("está mejorada", self.next_question(second)["text"])

    def test_a_small_job_gets_no_director_and_no_new_design(self):
        self.agents(self.size("small", touches=["a.html"]), {"match": "Task: cambio", "write": {"a.html": "x"}, "reply": reply()})
        self.session.start("mueve el título", level="L1")
        self.start_engine()
        self.question("merge")
        self.assertEqual([r["kind"] for r in self.store.all("SELECT DISTINCT kind FROM turns ORDER BY kind")], ["size", "worker"])
        self.assertFalse(git.ok(self.repo, "cat-file", "-e", f"{self.store.last_run()['branch']}:CHOICE.md"))

    def test_taste_is_an_idea_for_the_person_once_they_have_tried_it(self):
        no = {"verdict": "REVISE", "summary": "no", "issues": [{"severity": "P0", "file": None, "line": None, "rule": "look", "message": "pondría otro título", "fix_hint": None}]}
        first = self.refining(self.size("full"), {"match": "JUDGE.*already tried", "reply": no}, {"match": "SMALL sol más", "write": {"index.html": "v2"}, "reply": reply()}, judged=True, taste=["look"])
        self.session.answer("1, más", first["id"])
        text = self.next_question(first)["text"]
        self.assertIn("pondría otro título", text)
        self.assertIn("Ideas del revisor", text)
        self.assertRegex(text, r"Ha tardado: \d+ min, 1 vuelta, \d+ archivos?\n")

    def test_a_page_of_several_files_goes_back_whole_and_its_versions_are_opened(self):
        def no(n):
            return {"verdict": "REVISE", "summary": "no", "issues": [
                {"severity": "P0", "file": None, "line": None, "rule": "x", "message": f"fallo {i} de {n}", "fix_hint": None} for i in range(n)]}
        seen = reply() | {"preview": {"command": [], "url": "index.html", "routes": ["/", "/?theme=dark"]}}
        first = self.refining(self.size("full"), {"match": "JUDGE.*más", "times": 1, "reply": no(1)}, {"match": "JUDGE.*más", "times": 1, "reply": no(3)},
                              {"match": "fallo 0 de 1", "write": {"js/scene.js": "worse", "extra.css": "worse"}, "reply": reply()},
                              {"match": "SMALL sol más", "write": {"index.html": "v2", "js/scene.js": "better"}, "reply": seen}, judged=True)
        self.session.answer("1, más", first["id"])
        self.next_question(first)
        folder = Path(json.loads(self.store.meta(f"direction:{self.store.last_run()['id']}"))["prototypes"]["1"])
        self.assertEqual((folder / "js" / "scene.js").read_text(), "better")
        self.assertFalse((folder / "extra.css").exists(), "what only the worse one had")
        made = json.loads(self.store.meta(f"made:{self.store.last_run()['id']}"))[-1]
        self.assertEqual((made["choice"], made["files"], made["rounds"]), (1, len(io.tree(folder, ("old",))), 2))
        self.assertIn("theme=dark", (folder / "old" / "views.txt").read_text())

    def test_who_looks_at_the_job_sees_how_it_goes(self):
        first = self.refining(self.size("full"), {"match": "SMALL sol más", "sleep": 4, "write": {"index.html": "v2"}, "reply": reply()})
        self.session.answer("1, más", first["id"])
        self.wait(lambda: "vuelta 1, construyendo" in (self.store.find_task(self.store.last_run()["id"], "web")["reason"] or ""))
        self.next_question(first)

    def test_what_the_person_decides_meanwhile_is_not_overwritten(self):
        """Flock was still measuring when they said "full", and its own answer arrived later."""
        first = self.refining({**self.size("small"), "sleep": 4}, {"match": "SMALL sol más", "write": {"index.html": "v2"}, "reply": reply(summary="Entero")})
        self.session.answer("1, más", first["id"])
        self.wait(lambda: self.store.one("SELECT 1 x FROM events WHERE text LIKE 'Mejorando%'"))
        time.sleep(1)
        self.session.set_size("full")
        self.assertIn("Entero", self.next_question(first)["text"])
        self.assertEqual(self.events("Lo trato como cambio pequeño%"), 0)

    def test_an_internal_error_does_not_lose_the_prototype_nor_what_they_said(self):
        from unittest import mock
        first = self.refining(self.size("full"), {"match": "SMALL sol más", "write": {"index.html": "v2"}, "reply": reply(summary="Ahora sí")})
        with mock.patch("flock.common.io.copy_tree", side_effect=PermissionError("en uso")):
            self.session.answer("1, más", first["id"])
            second = self.next_question(first)
        self.assertIn("en uso", second["text"])
        self.session.answer("otra vez", second["id"])
        self.assertIn("Ahora sí", self.next_question(second)["text"])

    @unittest.skipIf(os.name == "nt", "making a symbolic link needs a permission in Windows")
    def test_who_builds_a_prototype_cannot_make_flock_write_outside(self):
        home, folder, engine = self.tmp / "person", self.tmp / "p1", self.idle_engine()
        (home / "tries").mkdir(parents=True)
        (home / "tries" / "mine").write_text("mine", encoding="utf-8")
        folder.mkdir()

        def agent(run_id, task_id, kind, make_turn, **options):
            make_turn(SimpleNamespace(account="uno", tool="mock", model="", effort=""))
            (folder / "index.html").write_text("x", encoding="utf-8")
            (folder / "authorized_keys").write_text("theirs", encoding="utf-8")
            for name in ("tries/1", "tries/2", "check"):  # Where Flock used to keep the copies of each version.
                (folder / ".flock" / name).parent.mkdir(parents=True, exist_ok=True)
                if not (folder / ".flock" / name).is_symlink():
                    (folder / ".flock" / name).symlink_to(home)
            return SimpleNamespace(ok=True, data=reply(), session_id=None), ""

        pack = SimpleNamespace(direction={"work": "frontend"}, manifest={}, direct=lambda *a, **k: SimpleNamespace(code=0, output=""))
        run_id = self.session.start("x", single=task("web"))
        for planted in (False, True):
            if planted:
                (folder / ".flock").rename(self.tmp / "away")
                (folder / ".flock").symlink_to(home)
            engine._ask_model = agent if not planted else lambda *a, **k: (SimpleNamespace(ok=True, data=reply(preview={"routes": ["/"]}), session_id=None), "")
            engine.config["critic"]["mode"] = "off"
            self.assertTrue(engine._build(run_id, pack, {}, {"choice": 1, "folder": str(folder), "open": "index.html", "prompt": "p"}, threading.Event(), "x"))
            self.assertEqual(sorted(p.relative_to(home).as_posix() for p in home.rglob("*")), ["tries", "tries/mine"])
