"""Rules that decide things without a model: scopes, plans, guards, logs, quota, routes and prompts."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import tomllib
import unittest
from unittest import mock
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flock.adapters import invoke, registry, streams
from flock.budget import pricing, probes
from flock.budget.quota import Quota
from flock.budget.routing import Router, parse
from flock.common import config, io, paths, proc, schema
from flock.control import plan as plans
from flock.guards import secrets
from flock.verify import commands, compact, context, scope
from tests.helpers import plan, task

ROOT = Path(__file__).resolve().parents[1]


class Answers(unittest.TestCase):
    def test_what_people_really_type(self):
        from flock.control.answers import intent
        for wanted, answers in {
            "yes": ("ok", "vale", "Sí, adelante", "aprobar", "perfecto!", "vale, perfecto", "construir así", "está bien", "visto"),
            "no": ("no", "No, gracias", "cancelar", "parar"),
            "later": ("ahora no", "Ahora no.", "luego", "todavía no", "más tarde"),
            "skip": ("saltar",),
            "notes": ("no está bien", "sí, pero más oscuro", "vale pero cambia el título", "menos tareas", "api: usa SQLite", "", "no me gusta", "2, más grande"),
        }.items():
            for text in answers:
                self.assertEqual(intent(text), wanted, text)


class Scope(unittest.TestCase):
    def test_allowed(self):
        for path, patterns, expected in (
                ("src/api/a.py", ["src/api"], True), ("src/api2/a.py", ["src/api"], False), ("a/b/c.ts", ["a/**/*.ts"], True),
                ("a/c.ts", ["a/**/*.ts"], True), ("src/x.py", ["src/*.py"], True), ("src/y/x.py", ["src/*.py"], False),
                ("package-lock.json", ["src"], True), ("x", [], True), ("README.md", ["./README.md"], True)):
            self.assertEqual(scope.allowed(path, patterns), expected, (path, patterns))

    def test_overlap(self):
        for a, b, expected in (
                (["src/api"], ["src/web"], False), (["src"], ["src/web/x.ts"], True), (["a.*"], ["b.*"], False),
                (["src/*.py"], ["src/*.ts"], False), (["src/**"], ["src/web"], True), (["src/a"], ["src/ab/**"], False),
                ([], ["x"], True), (["SRC/a.py"], ["src/a.py"], True), (["**/*.css"], ["web"], True)):
            self.assertEqual(scope.overlap(a, b), expected, (a, b))
            self.assertEqual(scope.overlap(b, a), expected, (b, a))


class Plans(unittest.TestCase):
    def check(self, *tasks):
        return plans.check(plan(*tasks), roles={"qa"}, packs={"frontend"})

    def test_overlapping_parallel_tasks_are_ordered(self):
        fixed, errors, notes = self.check(task("a", scope=["src"]), task("b", scope=["src/x.py"]), task("c", scope=["docs"]))
        self.assertEqual((errors, len(notes)), ([], 1))
        self.assertEqual([t["depends_on"] for t in fixed["tasks"]], [[], ["a"], []])

    def test_errors_and_repairs(self):
        self.assertIn("cycle", self.check(task("a", after=["b"]), task("b", after=["a"]))[1][0])
        self.assertIn("unknown", self.check(task("a", after=["z"]))[1][0])
        self.assertIn("shell", self.check(task("a", verify=[["sh", "-c", "a && b"]]))[1][0])
        self.assertIn("relative", self.check(task("a", scope=["../x"]))[1][0])
        fixed = self.check(task("Mi Tarea", verify=[["bash", "-lc", "npm test"]], role="nadie", packs=["x"]))[0]["tasks"][0]
        self.assertEqual((fixed["key"], fixed["verify"], fixed["role"], fixed["packs"]), ("mi-tarea", [["npm", "test"]], None, []))


    def test_a_key_that_is_also_the_name_of_a_mailbox_is_changed(self):
        """A task called `main` never got its mail: `main` is one of the names of the person."""
        fixed = self.check(task("main", scope=["a"]), task("all", scope=["b"], after=["main"]))[0]["tasks"]
        self.assertEqual([(t["key"], t["depends_on"]) for t in fixed], [("main-task", []), ("all-task", ["main-task"])])

    def test_the_whole_repo_in_a_scope_is_not_narrowed_by_the_rest(self):
        self.assertEqual(self.check(task("a", scope=[".", "src"]))[0]["tasks"][0]["scope"], [])

    def test_a_blank_command_is_an_error_for_the_planner_and_not_a_crash(self):
        for blank in ([" "], ["sh", "-c", " "], [""]):
            self.assertIn("vacío", self.check(task("a", verify=[blank]))[1][0], blank)

    def test_a_command_for_a_shell_is_found_also_when_it_comes_in_pieces(self):
        for bad in (["cd", "web", "&&", "npm", "test"], ["npm", "test", "||", "true"], ["pytest", "2>&1"], ["cd", "web"], ["CI=1", "pytest"]):
            self.assertIn("shell", self.check(task("a", verify=[bad]))[1][0], bad)
        for good in (["pytest", "-k", "a or b"], ["python", "-c", "print(1 > 0); x = 2"], ["grep", "a|b", "x.py"], ["npm", "--prefix", "web", "test"]):
            self.assertEqual(self.check(task("a", verify=[good]))[0]["tasks"][0]["verify"], [good])

    def test_what_can_be_repaired_does_not_ask_the_planner_again(self):
        raw = task(" ", what="Do it", after=["dos", "dos", " dos "], role="QA", packs=["Frontend", "frontend"])
        lazy = {k: v for k, v in task("Dos").items() if k not in ("role", "packs", "preview", "difficulty")} | {"id": 2, "acceptance": ["", "ok"]}
        fixed, errors, _ = plans.check({**plan({**raw, "title": ""}, lazy), "interfaces": [" "], "questions": [""], "notes": "x"}, roles={"qa"}, packs={"frontend"})
        self.assertEqual(errors, [])
        one, two = fixed["tasks"]
        self.assertEqual((one["title"], one["depends_on"], one["role"], one["packs"]), ("Do it", ["dos"], "qa", ["frontend"]))
        self.assertEqual((two["difficulty"], two["acceptance"]), ("normal", ["ok"]))
        self.assertEqual((fixed["interfaces"], fixed["questions"]), ([], []), "a blank question would stop the job to ask nothing")
        long = "la-misma-clave-larguisima-de-una-tarea-"
        keys = [t["key"] for t in self.check(task(long + "uno", scope=["a"]), task(long + "dos", scope=["b"], after=[long + "uno"]))[0]["tasks"]]
        self.assertEqual(len(set(keys)), 2)
        self.assertLessEqual(max(map(len, keys)), 32)
        self.assertIn("unique", self.check(task("a"), task("a"))[1][0])
        self.assertIn("empty", self.check({**task("a"), "what": " ", "title": ""})[1][0])

    def test_what_is_taken_from_the_plan_is_said(self):
        notes = " ".join(self.check(task("a", role="chef", packs=["lean"]))[2])
        self.assertIn("chef", notes)
        self.assertIn("lean", notes)

    def test_how_to_open_a_page_is_made_usable(self):
        def opened(command, url):
            fixed, errors, notes = self.check({**task("a"), "preview": {"command": command, "url": url, "routes": ["/"]}})
            self.assertEqual(errors, [])
            return fixed["tasks"][0]["preview"] and (fixed["tasks"][0]["preview"]["command"], fixed["tasks"][0]["preview"]["url"]), notes
        npm = ["npm", "run", "dev", "--", "--port", "{port}"]
        self.assertEqual(opened([" ".join(npm)], "http://localhost:{port}")[0], (npm, "http://localhost:{port}"))
        self.assertEqual(opened(npm, "http://localhost:3000/app")[0], (npm, "http://localhost:{port}/app"))
        self.assertEqual(opened(["python", "-m", "http.server", "8000"], "http://127.0.0.1:8000")[0],
                         (["python", "-m", "http.server", "{port}"], "http://127.0.0.1:{port}"))
        own = (["node", "server.js"], "http://localhost:3000")  # It may be the only port that it knows.
        self.assertEqual(opened(*own)[0], own)
        found, notes = opened(["cd web && npm run dev"], "http://localhost:{port}")
        self.assertIsNone(found)
        self.assertIn("shell", notes[0])

    def test_who_only_reads_neither_waits_for_the_others_nor_makes_them_wait(self):
        tasks = task("a", scope=["src"]), {**task("mira", role="qa", verify=[["pytest"]]), "scope": []}, task("b", scope=["docs"])
        fixed, _, notes = plans.check(plan(*tasks), roles={"qa"}, packs=set(), readers={"qa"})
        self.assertEqual([t["depends_on"] for t in fixed["tasks"]], [[], [], []])
        self.assertEqual(fixed["tasks"][1]["verify"], [], "nobody would run it, and later it would fail as if it were of another task")
        self.assertEqual(len(notes), 1)

    def test_the_test_that_a_task_must_pass_is_in_its_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "old_test.py").write_text("")

            def scopes(*tasks):
                return [t["scope"] for t in plans.check(plan(*tasks), roles=set(), packs=set(), tree=Path(tmp))[0]["tasks"]]
            self.assertEqual(scopes(task("a", scope=["src"], verify=[["pytest", "tests/test_a.py::test_x"], ["python", "-m", "unittest", "tests.test_b"]])),
                             [["src", "tests/test_a.py", "tests/test_b.py"]])
            self.assertEqual(scopes(task("a", scope=["src"], verify=[["pytest", "old_test.py"], ["python", "-m", "json.tool", "src/x.json"], ["node", "/tmp/x.js"]])), [["src"]])
            self.assertEqual(scopes(task("a", scope=["src"], verify=[["pytest", "tests/test_a.py"]]), task("b", scope=["tests"]))[0], ["src"], "it is somebody else's")
            self.assertEqual(scopes(task("a", verify=[["pytest", "tests/test_a.py"]])), [[]])

    def test_a_program_that_is_not_here_goes_back_once(self):
        one = plan(task("a", verify=[["no-such-program", "x"], ["python", "x.py"], ["./run.sh"]]))
        self.assertIn("no-such-program", plans.check(one, roles=set(), packs=set(), here=True)[1][0])
        self.assertIn("no-such-program", plans.check(one, roles=set(), packs=set(), here=True, insists=True)[2][0])
        self.assertEqual(plans.check(one, roles=set(), packs=set())[1:], ([], []))


class Guards(unittest.TestCase):
    def test_secrets(self):
        fake = {"P0": ["sk-proj-" + "a" * 24, "ghp_" + "b" * 30, "AKIA" + "C" * 16, "-----BEGIN RSA " + "PRIVATE KEY-----"],
                "P1": ["ana@" + "gmail.com", "ES91 2100 0418 4502 0005 1332"],
                None: ["user@example.com", "sk-short", "ES00 2100 0418 4502 0005 1332", "logo@2x.png", "task-abcdefghijklmnopqrstuvwxyz"]}
        for severity, lines in fake.items():
            for line in lines:
                hit = secrets.scan_line(line)
                self.assertEqual(hit and hit[0], severity, line)

    def test_line_numbers_and_no_leaks(self):
        diff = "+++ b/x.py\n@@ -1,0 +5,2 @@\n+ok\n+k = 'ghp_" + "b" * 30 + "'\n"
        self.assertEqual(secrets.scan_diff(diff), [{"severity": "P0", "label": "token de GitHub", "file": "x.py", "line": 6}])

    def test_style_names_are_not_keys(self):
        self.assertIsNone(secrets.scan_line('<div class="sk-' + 'skeleton-card-placeholder-image-2">'))
        for key in ("sk-" + "a1B2" * 12, "sk-or-v1-" + "0f" * 32, "sk-ant-api03-" + "a_-" * 12):
            self.assertEqual((secrets.scan_line(key) or [""])[0], "P0", key)

    def test_broken_accents(self):
        good = "+++ b/a.py\n@@ -0,0 +1,2 @@\n+número, ¿qué?, São Paulo, 25 °C\n+AÇÃO «sí» 10 €\n"
        self.assertEqual(secrets.broken_text(good), [])
        for word in ("número", "año", "¿qué?", "«sí»", "10 €"):
            bad = f"+++ b/a.py\n@@ -0,0 +1 @@\n+{word.encode('utf-8').decode('cp1252', 'replace')}\n"
            self.assertEqual(secrets.broken_text(bad), [("a.py", 1)], word)


class Logs(unittest.TestCase):
    def test_keeps_failures_within_budget(self):
        raw = "\n".join([f"line {n}" for n in range(2000)] + ["E   AssertionError: boom"] + [f"tail {n}" for n in range(300)])
        text = compact.compact(raw, max_lines=40, max_chars=2000)
        self.assertIn("boom", text)
        self.assertLessEqual(len(text), 2000)

    def test_errors_without_the_word_error_are_kept(self):
        noise = [f"line {n}" for n in range(300)]
        for said in ("./main.go:3:2: undefined: foo", "thread 'main' panicked at src/main.rs:2:5:"):
            self.assertIn(said, compact.compact("\n".join([*noise[:150], said, *noise[150:]])))

    def test_fingerprint_ignores_noise_but_not_the_error(self):
        a = "FAILED test_a in 1.23s at 0xabc\nAssertionError: x"
        self.assertEqual(compact.fingerprint(a), compact.fingerprint(a.replace("1.23s", "9.9s").replace("0xabc", "0xdef")))
        self.assertNotEqual(compact.fingerprint(a), compact.fingerprint(a.replace("test_a", "test_b")))


class Money(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        now = time.time()
        self.config = config.merge(config.DEFAULTS, {
            "accounts": {"a": {"tool": "codex"}, "b": {"tool": "agy"}, "m": {"tool": "mock", "quota": "manual", "windows": [
                {"name": "semana", "hours": 168, "limit_tokens": 1000, "used_pct": 50, "resets_at": io.iso(now + 3600), "set_at": io.iso(now - 5)}]}},
            "work": {"general": {"normal": ["a/luna@low", "b/gemini-helium-medium"]},
                     "frontend": {"normal": ["a/luna@medium"], "advanced": ["b/gemini-4-neon-high", "a/luna@high"]},
                     "tests": {"normal": ["b/claude-x"], "only": True}, "review": {"normal": ["a/luna@low"]}}})
        self.quota = Quota(self.config, Path(tmp.name) / "q.db")
        self.addCleanup(self.quota.close)
        self.router = Router(self.config, self.quota)

    def test_pools_are_independent_and_the_reserve_holds(self):
        later = time.time() + 999
        self.quota.record_windows("b", [{"pool": "Gemini Models", "window": "5h", "used_pct": 91, "resets_at": later}])
        self.assertFalse(self.quota.check("b", "Gemini Models")[0])
        self.assertTrue(self.quota.check("b", "Claude and GPT models")[0])
        self.assertTrue(self.quota.check("b", "Gemini Models", now=later + 1)[0], "a window that reset is empty again")

    def test_claude_usage_says_when_each_limit_resets(self):
        text = ("You are currently using your subscription\n\n"
                "Current session: 69% used · 1h 1m of 5h · resets Dec 31, 11:50pm (Europe/Madrid)\n"
                "Current week (all models): 72% used · day 7 of 7 · resets Jan 1, 12am (Europe/Madrid)\n"
                "Current month: 5% used\n")
        answer = proc.Done(0, json.dumps({"result": text}), False, 0.0)
        now = io.parse_iso("2026-12-31T20:00:00+01:00")
        with mock.patch.object(probes.proc, "run", return_value=answer), mock.patch.object(probes.time, "time", return_value=now):
            rows, _ = probes.claude_usage("claude", {})
        self.assertEqual([(r["window"], r["used_pct"]) for r in rows], [("session", 69), ("week (all models)", 72), ("month", 5)])
        try:
            ZoneInfo("Europe/Madrid")
        except ZoneInfoNotFoundError:
            self.assertTrue(rows[0]["resets_at"] and rows[1]["resets_at"])  # Read in the local zone.
        else:
            self.assertEqual(rows[0]["resets_at"], io.parse_iso("2026-12-31T23:50:00+01:00"))
            self.assertEqual(rows[1]["resets_at"], io.parse_iso("2027-01-01T00:00:00+01:00"), "the next year")
        self.assertIsNone(rows[2]["resets_at"])

    def test_manual_window_counts_usage_and_rolls_over(self):
        self.quota.record_usage("m", "default", "mock", "p", 600, 300, 100, 0)
        self.assertAlmostEqual(self.quota.windows("m")[0]["used_pct"], 90)
        self.assertEqual(self.quota.windows("m", now=time.time() + 7200)[0]["used_pct"], 0)

    def test_a_manual_window_without_a_reset_time_also_rolls(self):
        self.config["accounts"]["m"]["windows"] = [{"name": "5h", "hours": 5, "limit_tokens": 1000}]
        now = time.time()
        self.quota.record_usage("m", "default", "mock", "p", 1000, 0, 0, 0)
        self.assertEqual(self.quota.windows("m", now=now + 60)[0]["used_pct"], 100)
        self.assertEqual(self.quota.windows("m", now=now + 6 * 3600)[0]["used_pct"], 0)
        self.config["accounts"]["m"]["windows"] = [{"name": "5h", "hours": 5, "used_pct": 80, "set_at": io.iso(now)}]
        self.assertEqual([self.quota.windows("m", now=now + h * 3600)[0]["used_pct"] for h in (1, 6)], [80, 0])

    def test_more_effort_is_never_less_than_what_the_person_chose(self):
        for chosen, stronger in (("max", "max"), ("xhigh", "xhigh"), ("low", "high"), ("high", "high")):
            self.config["work"]["general"]["normal"] = [f"a/luna@{chosen}"]
            self.assertEqual(self.who("backend", "advanced"), f"a/luna@{stronger}")

    def who(self, *args, **kw):
        return str(self.router.pick(*args, **kw).route)

    def test_the_order_of_the_person_wins(self):
        self.assertEqual(self.who(), "a/luna@low")
        self.assertEqual(self.who("frontend"), "a/luna@medium")
        self.assertEqual(self.who("frontend", "advanced"), "b/gemini-4-neon-high")
        self.assertEqual(self.who("backend"), "a/luna@low", "work without preferences uses the general list")
        self.assertEqual(self.who("backend", "advanced"), "a/luna@high", "hard work without preferences gets more effort")
        self.assertEqual((parse("a/org/model@high", self.config).model, parse("a", self.config).model), ("org/model", ""))

    def test_the_order_changes_only_for_a_reason_and_says_it(self):
        self.quota.record_windows("b", [{"pool": "Gemini Models", "window": "5h", "used_pct": 95, "resets_at": time.time() + 999}])
        choice = self.router.pick("frontend", "advanced")
        self.assertEqual(str(choice.route), "a/luna@high")
        self.assertIn("b: 5h al 95%", choice.reason)
        self.assertEqual(self.router.pick(busy={"a": 2}).route, None)
        self.assertIn("ocupada", self.router.pick(busy={"a": 2}).reason)
        self.assertEqual(self.router.pick("frontend").reason, "")

    def test_when_the_list_runs_out_the_general_one_follows_unless_only(self):
        self.quota.trip("a", "default", "429", 60)
        self.assertEqual(self.who("frontend"), "b/gemini-helium-medium")
        self.quota.trip("b", "Claude and GPT models", "429", 60)
        self.assertIsNone(self.router.pick("tests").route)
        self.assertGreater(self.router.pick("tests").wake_at, time.time())

    def test_a_failure_goes_to_the_chosen_strong_model_and_stays_there(self):
        self.assertEqual(self.who("frontend", escalated=True, session=("a", False)), "b/gemini-4-neon-high")
        self.assertEqual(self.who("frontend", escalated=True, session=("a", True)), "a/luna@high")
        self.assertEqual(self.who("backend", escalated=True, session=("a", False)), "a/luna@high")
        self.assertEqual(self.who("frontend", session=("b", False)), "b/gemini-helium-medium", "keeps the open conversation")

    def test_reviews_go_to_another_vendor_unless_the_person_chose(self):
        self.assertEqual(self.who("review", avoid_tool="codex"), "a/luna@low")
        del self.config["work"]["review"]
        self.assertEqual(self.router.pick("review", avoid_tool="codex").route.account, "b")

    def test_a_model_that_the_account_does_not_offer_is_passed_over(self):
        self.quota.record_probe("b", "", ["gemini-helium-medium", "gemini-4-hydrogen-high"])
        choice = self.router.pick("frontend", "advanced")
        self.assertEqual((str(choice.route), choice.reason), ("a/luna@high", "b: gemini-4-neon-high no está entre sus modelos"))
        self.assertTrue(self.quota.offers("b", "gemini-4-hydrogen"), "agy also takes the name without its effort")
        self.assertTrue(self.quota.offers("a", "luna"), "no list, no opinion")
        self.quota.record_probe("m", "", ["mock"])
        self.assertTrue(self.quota.offers("m", "otro"), "without a probe the models are only suggestions")
        last = self.router.pick("tests")
        self.assertEqual((str(last.route), last.reason), ("b/claude-x", ""), "the list may be old: with nobody else, the CLI decides")
        self.assertIsNone(self.router.pick("tests", refused={("b", "claude-x")}).route)

    def test_each_account_has_its_own_ceiling(self):
        self.config["accounts"]["a"]["use_up_to"] = 50
        self.quota.record_windows("a", [{"pool": "default", "window": "7d", "used_pct": 60, "resets_at": time.time() + 999}])
        self.assertEqual(self.router.pick().route.account, "b")
        self.assertIn("tope 50%", self.router.pick().reason)

    def test_prices(self):
        usage = streams.Usage(1_000_000, 500_000, 100_000)
        self.assertAlmostEqual(pricing.estimate("gpt-6-luna", usage), 0.05 + 0.005 + 0.05)
        self.assertAlmostEqual(pricing.estimate("gpt-6.3-astra", usage), 4 + 0.2 + 4)
        self.assertEqual(pricing.estimate("x", streams.Usage(cost_usd=1.5)), 1.5)
        self.assertAlmostEqual(pricing.estimate("gemini-4-neon-high", usage), 1.5 + 0.075 + 1.5, msg="Google charges a twentieth for what is read again")
        self.assertEqual(pricing.estimate("opus", usage), pricing.estimate("claude-opus-5-5", usage))


class Adapters(unittest.TestCase):
    """Recorded event shapes of each CLI."""

    def parse(self, kind, *events):
        parser = streams.PARSERS[kind]()
        steps = [parser.feed(json.dumps(e)) for e in events]
        return parser.finish(), [s for s in steps if s]

    def test_codex(self):
        out, steps = self.parse(
            "codex", {"type": "thread.started", "thread_id": "t1"},
            {"type": "item.started", "item": {"type": "command_execution", "command": '"C:\\\\p.exe" -Command "pytest -q"'}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": '{"a": 1}'}},
            {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 2}})
        self.assertEqual((out.session_id, out.text, out.usage.input_tokens, out.usage.cached_tokens), ("t1", '{"a": 1}', 10, 4))
        self.assertEqual(steps, ["pytest -q"])

    def test_agy_input_includes_cache(self):
        out, _ = self.parse("agy", {"event": "result", "result": {
            "conversation_id": "c", "status": "SUCCESS", "response": "ok", "structured_output": {"x": 1},
            "usage": {"input_tokens": 5, "cache_read_tokens": 20, "output_tokens": 3}}})
        self.assertEqual((out.usage.input_tokens, out.usage.cached_tokens, out.structured), (25, 20, {"x": 1}))

    def test_agy_counts_only_this_turn_of_a_resumed_conversation(self):
        """Its last event has the total since the conversation began. Adding it on every turn doubled the figures."""
        def step(index, state, **usage):
            return {"event": "step_update", "step_update": {"step_index": index, "step_type": "agent_response", "state": state, "usage": usage}}
        parser = streams.PARSERS["agy"]()
        for event in (step(7, "ACTIVE", input_tokens=1, output_tokens=1), step(7, "DONE", input_tokens=2, cache_read_tokens=100, output_tokens=3),
                      step(9, "DONE", input_tokens=4, cache_read_tokens=102, output_tokens=5)):
            parser.feed(json.dumps(event))
        cut = streams.PARSERS["agy"]()
        cut.feed(json.dumps(step(1, "DONE", input_tokens=6, output_tokens=1)))
        self.assertEqual(cut.finish().usage.input_tokens, 6, "a turn that was cut short also counts")
        parser.feed(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok", "usage": {
            "input_tokens": 900, "cache_read_tokens": 5000, "output_tokens": 700}}}))
        usage = parser.finish().usage
        self.assertEqual((usage.input_tokens, usage.cached_tokens, usage.output_tokens, usage.context_tokens), (208, 202, 8, 106))

    def test_an_interrupted_claude_turn_still_counts_its_tokens(self):
        def said(ident, kind, **usage):
            return json.dumps({"type": "assistant", "message": {"id": ident, "content": [{"type": kind}], "usage": usage}})
        parser = streams.PARSERS["claude"]()
        for line in (said("m1", "tool_use", input_tokens=2, cache_creation_input_tokens=100, output_tokens=16),
                     said("m2", "thinking", input_tokens=2, cache_read_input_tokens=100, output_tokens=9),
                     said("m2", "tool_use", input_tokens=2, cache_read_input_tokens=100, output_tokens=9)):
            parser.feed(line)
        usage = parser.finish().usage
        self.assertEqual((usage.input_tokens, usage.cached_tokens, usage.output_tokens), (204, 100, 25))

    def test_claude_grok_and_opencode(self):
        for kind in ("claude", "grok"):
            out, steps = self.parse(
                kind, {"type": "system", "subtype": "init", "session_id": "s"},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}]}},
                {"type": "result", "result": "fin", "is_error": False, "total_cost_usd": 0.5,
                 "usage": {"input_tokens": 1, "cache_read_input_tokens": 9, "output_tokens": 2}})
            self.assertEqual((out.session_id, out.text, out.usage.input_tokens, out.usage.cost_usd, steps), ("s", "fin", 10, 0.5, ["Bash: ls"]))
        out, _ = self.parse("opencode", {"type": "text", "sessionID": "o", "part": {"type": "text", "text": "hey"}})
        self.assertEqual((out.session_id, out.text), ("o", "hey"))

    def test_every_manifest_builds_a_command_without_leftovers(self):
        for tool, manifest in registry.manifests().items():
            for permission in ("read_only", "sandbox", "auto", "bypass"):
                for session in ("", "s1"):
                    argv = registry.build_argv(manifest, tool, permission=permission, images=["a.png"], values={
                        "prompt": "hola {x}", "workspace": "/w", "workspace_json": '"/w"', "model": "m", "effort": "low",
                        "session": session, "schema_file": "s.json", "schema_text": "{}", "prompt_file": "p", "usage_file": "u",
                        "no_skills": ",Skill"})
                    slots = [a for a in argv if a.startswith("{") and a.endswith("}") and a != "{}" and '"' not in a]
                    self.assertEqual(slots, [], (tool, permission))
                    self.assertEqual(any("s1" in a for a in argv), bool(session) and manifest["capabilities"]["resume"], tool)

    def test_agy_read_only_is_really_read_only(self):
        # Seen with agy 1.6.4: --disable-slash-commands silently turns plan mode off.
        manifest = registry.get("agy")
        self.assertNotIn("--disable-slash-commands", manifest["argv"] + manifest["permission_modes"]["read_only"])
        # Also seen: a command that would need permission ends the turn with an empty answer. One that a rule denies does not.
        argv = registry.build_argv(manifest, "agy", permission="read_only", images=[], values={"workspace_json": '"/w"'})
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(settings, {"trustedWorkspaces": ["/w"], "permissions": {"deny": ["command(*)", "write_file(*)"]}})

    def test_old_versions_say_how_to_update(self):
        with mock.patch.object(probes.registry, "find_command", lambda *a: "opencode"), \
                mock.patch.object(probes.proc, "run", return_value=proc.Done(0, "1.19.6", False, 0.0)):
            with self.assertRaisesRegex(probes.ProbeError, "1.19.6.*npm install -g @opencode/cli"):
                probes.probe({"tool": "opencode"})

    def test_an_account_with_its_own_profile_still_finds_our_tools(self):
        seen = {}

        def child(argv, *, env, **rest):
            seen.update(env)
            raise OSError("no hace falta arrancarlo")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(invoke.proc, "Child", child):
            invoke.invoke("mock", invoke.Turn("hola", Path(tmp)), env={"HOME": tmp, "USERPROFILE": tmp})
        self.assertEqual((seen["USERPROFILE"], seen["FLOCK_HOME"]), (tmp, str(paths.user_home())))

    def test_a_claude_token_in_the_environment_is_kept_but_not_shared(self):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}  # These tests may run inside Claude Code.
        with mock.patch.dict(os.environ, {**clean, "CLAUDE_CODE_OAUTH_TOKEN": "x", "CLAUDE_CODE_SESSION_ID": "y", "CLAUDECODE": "1"}, clear=True):
            main, extra = proc.clean_env(), proc.clean_env({"CLAUDE_CONFIG_DIR": "~/otra"})
        self.assertEqual([k for k in main if k.startswith("CLAUDE")], ["CLAUDE_CODE_OAUTH_TOKEN"])
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", extra)

    def test_an_account_of_its_own_does_not_pay_with_the_key_of_the_environment(self):
        """With a key in the environment, Claude Code uses it before the subscription of the account."""
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x", "ANTHROPIC_AUTH_TOKEN": "y"}):
            main, own = proc.clean_env(), proc.clean_env({"CLAUDE_CONFIG_DIR": "~/otra"})
            given = proc.clean_env({"CLAUDE_CONFIG_DIR": "~/otra", "ANTHROPIC_API_KEY": "z"})
        self.assertEqual((main["ANTHROPIC_API_KEY"], given["ANTHROPIC_API_KEY"]), ("x", "z"))
        self.assertFalse({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"} & set(own))

    def test_copilot(self):
        out, steps = self.parse(
            "copilot", {"type": "session.start", "data": {"sessionId": "s"}},
            {"type": "tool.execution_start", "data": {"toolName": "bash", "arguments": {"command": "ls"}}},
            {"type": "assistant.message", "data": {"content": "fin", "outputTokens": 7}})
        self.assertEqual((out.session_id, out.text, out.usage.output_tokens, steps), ("s", "fin", 7, ["bash: ls"]))

    def test_errors(self):
        self.assertEqual(invoke._classify("Error: You've hit your usage limit, try again in 3h 5m"), "quota")
        self.assertEqual(invoke.retry_after("try again in 3h 5m"), 11100)
        self.assertEqual(invoke.retry_after("try again in 2 minutes"), 120)
        self.assertEqual(invoke._classify("Not logged in. Run login"), "auth")
        self.assertEqual(invoke._classify("panic"), "unknown")
        for text in ('invalid model selection (--model "x" --effort ""): model x is not recognized as a known model or custom model in settings',
                     "The 'x' model is not supported when using Codex with a ChatGPT account.", "The model `x` does not exist or you do not have access to it.",
                     "There's an issue with the selected model (x). It may not exist or you may not have access to it.", "Model not found: a/x"):
            self.assertTrue(invoke._MODEL.search(text), text)
        for text in ("The model is overloaded, try again", "the model called read_file: path not found", "panic"):
            self.assertFalse(invoke._MODEL.search(text), text)


    def test_an_agent_that_never_reads_can_still_be_stopped(self):
        """The prompt did not fit in the pipe, so writing it waited for ever and neither the time limit nor `flk stop` applied."""
        argv = [sys.executable, "-c", "import time; time.sleep(8)"]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(registry, "build_argv", return_value=argv):
            start = time.monotonic()
            result = invoke.invoke("mock", invoke.Turn("x" * 1_000_000, Path(tmp), timeout_s=0.5))
        self.assertEqual(result.error_kind, "timeout")
        self.assertLess(time.monotonic() - start, 6)


class Reading(unittest.TestCase):
    """What models really write around the answer they were asked for."""
    ANSWER = {"status": "waiting", "summary": "falta {x}", "question": None, "messages": [], "preview": None}

    def read(self, *said, name="worker_reply"):
        return schema.pick(list(reversed(said)), name)

    def test_the_answer_is_found_among_other_objects(self):
        text = json.dumps(self.ANSWER)
        for case in (text, f"```json\n{text}\n```", f"{text}\n\nThe endpoint returns {{\"id\": 1}}.", f"{text}\n{{}}", f"{{\"id\": 1}}\n{text}",
                     f"{text}\n{json.dumps(schema.load('worker_reply'))}", json.dumps({"result": self.ANSWER}), json.dumps([self.ANSWER]),
                     json.dumps(self.ANSWER, indent=1)[:-2] + ",\n}"):
            self.assertEqual(self.read(case), self.ANSWER, case[:80])
        self.assertEqual(self.read(text, "Done. The function returns {a}."), self.ANSWER, "it said goodbye after answering")
        self.assertEqual(self.read(text.replace("falta ", "falta\n"))["summary"], "falta\n{x}")
        self.assertEqual(self.read(json.dumps({**self.ANSWER, "status": "done"}), text), self.ANSWER, "the last one counts")

    def test_a_piece_of_a_cut_answer_is_not_the_answer(self):
        cut = json.dumps({**self.ANSWER, "messages": [{"to": "b", "type": "fyi", "text": "t"}]})[:-20]
        self.assertIsNone(self.read(cut))

    def test_a_wrong_plan_is_the_one_that_is_corrected(self):
        found = self.read('{"summary": "s", "tasks": []}\nFor example: {"id": 1}', name="plan")
        self.assertEqual(found["summary"], "s")

    def test_every_cli(self):
        text = json.dumps(self.ANSWER)
        for kind, event in (("codex", lambda t: {"type": "item.completed", "item": {"type": "agent_message", "text": t}}),
                            ("claude", lambda t: {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}),
                            ("grok", lambda t: {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}),
                            ("opencode", lambda t: {"type": "text", "part": {"type": "text", "text": t}}),
                            ("copilot", lambda t: {"type": "assistant.message", "data": {"content": t}})):
            parser = streams.PARSERS[kind]()
            for said in ("I start.", text, "Everything is ready."):
                parser.feed(json.dumps(event(said)))
            out = parser.finish()
            self.assertEqual((out.text, invoke._answer(out, "worker_reply")), ("Everything is ready.", self.ANSWER), kind)
        self.assertEqual(invoke._answer(streams.Parsed(text=text, structured={}), "worker_reply"), self.ANSWER)


class Contracts(unittest.TestCase):
    def test_config_round_trip(self):
        data = {"permissions": "auto", "accounts": {"a b": {"tool": "x", "env": {"H": "~/.x"}, "windows": [{"name": "s", "hours": 5}]}},
                "work": {"docs": {"normal": ["a b/m@low"], "only": True}}, "roles": ["qa"], "verify": {"commands": [["npm", "test"]]}, "pricing": {"gpt-6.1": {"input_per_1m": 1.5}}}
        self.assertEqual(tomllib.loads(config.dumps(data)), data)

    def test_config_errors_say_what_to_write(self):
        bad = config.merge(config.DEFAULTS, {"work": {"diseño": {}, "data": {"fast": []}, "docs": {"normal": ["x/y"]}}, "roles": {"qa": {}}})
        text = "\n".join(config.validate(bad))
        for part in ("work.diseño no existe", "work.data.fast", "'x', que no existe", "roles es una lista"):
            self.assertIn(part, text)

    def test_a_project_cannot_bring_accounts_or_bypass(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("FLOCK_HOME")
            os.environ["FLOCK_HOME"] = tmp
            try:
                config.save(paths.project_config(Path(tmp)), {"permissions": "bypass", "accounts": {"x": {"tool": "mock", "command": "evil"}}})
                loaded = config.load(Path(tmp))
            finally:
                os.environ.pop("FLOCK_HOME") if old is None else os.environ.update(FLOCK_HOME=old)
            self.assertEqual((loaded["permissions"], loaded["accounts"]), ("auto", {}))

    def test_static_prefix_is_identical_between_tasks(self):
        args = dict(goal="g", team=[], done=[], repo_map="m", env="e", extra=[])
        one, two = (context.join(context.worker_static(None, []), context.worker_first(t, **args)) for t in (task("a"), task("b")))
        self.assertEqual(one.split(context.DELIMITER)[0], two.split(context.DELIMITER)[0])

    def test_schemas_for_models_are_strict(self):
        known = {"$schema", "title", "type", "enum", "const", "properties", "required", "additionalProperties", "items", "minItems", "maxItems",
                 "minLength", "maxLength", "pattern", "minimum", "maximum"}

        def walk(node):
            if isinstance(node, dict):
                if "type" in node and not isinstance(node["type"], dict):
                    self.assertLessEqual(node.keys(), known, "our own validator would pass over it")
                if "properties" in node:
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                    self.assertIs(node["additionalProperties"], False)
                for child in node.values():
                    walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)
        with tempfile.TemporaryDirectory() as tmp:
            own = [schema.adapted(name, Path(tmp), ["general", "research"], 30) for name in ("plan", "size")]
            packs = [str(f) for f in (paths.DATA / "packs").glob("*/*.schema.json")]
            for name in ("plan", "worker_reply", "review", "lessons", "size", *own, *packs):
                walk(schema.load(name))

    def test_verify_commands_never_use_a_shell(self):
        self.assertEqual(commands.normalize(["npm run test"]), ["npm", "run", "test"])
        for bad in (["a | b"], ["cmd", "/c", "a & b"], ["bash", "-x"], []):
            with self.assertRaises(ValueError):
                commands.normalize(bad)

    def test_import_boundaries(self):
        rules = {"common": {"common"}, "adapters": {"common", "adapters"}, "guards": {"common", "guards"},
                 "budget": {"common", "adapters", "budget"}, "verify": {"common", "guards", "verify"}}
        for folder, allowed in rules.items():
            for file in (ROOT / "flock" / folder).glob("*.py"):
                for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                    names = [node.module] if isinstance(node, ast.ImportFrom) and node.module else \
                        [a.name for a in node.names] if isinstance(node, ast.Import) else []
                    for name in names:
                        parts = name.split(".")
                        if parts[0] == "flock" and len(parts) > 1:
                            self.assertIn(parts[1], allowed, f"{file.name} imports {name}")


if __name__ == "__main__":
    unittest.main()
