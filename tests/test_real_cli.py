"""The vendors' real CLIs, with a pretend model behind them: no account, no tokens.

Runs for each CLI that is installed. It is the way to notice that an update renamed a flag.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from flock.adapters import invoke, registry
from flock.budget import pricing
from flock.control.engine import Engine
from tests.fake_model import Fake

KEY = "fake-key-000000"


class RealCli:
    tool = ""
    model = "fake"

    def setUp(self):
        if not registry.find_command(self.tool):
            self.skipTest(f"{self.tool} is not installed")
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home, self.work = self.tmp / "home", self.tmp / "work"
        self.home.mkdir()
        self.work.mkdir()
        subprocess.run(["git", "init", "-q", str(self.work)], check=True)
        self.fake = Fake()
        self.addCleanup(self.fake.server_close)
        self.addCleanup(self.fake.shutdown)

    def turn(self, prompt, **options):
        self.steps = []
        result = invoke.invoke(self.tool, invoke.Turn(prompt, self.work, model=self.model, timeout_s=90, **options), env=self.env(),
                               on_step=self.steps.append)
        self.assertEqual((result.error_kind, result.error), ("none", ""))
        return result

    REPLY = json.dumps({"status": "done", "summary": "hecho", "question": None, "messages": [], "preview": None})

    def test_works_answers_and_continues_the_conversation(self):
        first = self.turn(f"WRITE a.txt TEXT hola\nREPLY {self.REPLY}", schema="worker_reply", permission="auto")
        self.assertEqual((self.work / "a.txt").read_text().strip(), "hola", "it works inside its own folder")
        self.assertEqual(first.data, json.loads(self.REPLY))
        self.assertTrue(first.session_id)
        self.assertGreater(first.usage.output_tokens, 0)
        self.assertGreater(first.usage.input_tokens, first.usage.cached_tokens)
        self.assertGreater(first.usage.cached_tokens, 0)
        self.assertTrue(any("a.txt" in s for s in self.steps), self.steps)
        again = self.turn(f"WRITE b.txt TEXT adios\nREPLY {self.REPLY}", schema="worker_reply", permission="auto", session_id=first.session_id)
        self.assertEqual((self.work / "b.txt").read_text().strip(), "adios")
        self.assertEqual(again.session_id, first.session_id)
        self.assertTrue(any("a.txt" in text and "b.txt" in text for text in (json.dumps(r["body"].get("messages") or r["body"].get("input")) for r in self.fake.requests)),
                        "it remembers the first turn")

    def test_read_only_cannot_write(self):
        result = self.turn(f"WRITE a.txt TEXT hola\nREPLY {self.REPLY}", schema="worker_reply", permission="read_only")
        self.assertFalse((self.work / "a.txt").exists())
        self.assertEqual(result.data["status"], "done")

    def test_long_prompts_and_accents(self):
        result = self.turn("ñandú " * 8000 + f"\nREPLY {self.REPLY.replace('hecho', 'año')}", schema="worker_reply", permission="auto")
        self.assertEqual(result.data["summary"], "año")

    def test_every_permission_mode_is_accepted(self):
        for mode in ("auto", "bypass"):
            self.turn(f"REPLY {self.REPLY}", permission=mode)

    def test_each_turn_of_a_conversation_counts_only_its_own_tokens(self):
        notes: dict[str, str] = {}
        engine = SimpleNamespace(store=SimpleNamespace(meta=lambda key, *value: notes.update({key: value[0]}) if value else notes.get(key)))
        session, spent, costs = None, [], []
        for name in ("a.txt", "b.txt", "c.txt"):
            result = self.turn(f"WRITE {name} TEXT hola\nREPLY {self.REPLY}", session_id=session)
            session, usage = result.session_id, result.usage
            if usage.whole:
                Engine._only_this_turn(engine, session, usage)
            spent.append((usage.input_tokens, usage.cached_tokens, usage.output_tokens))
            costs.append(pricing.estimate(self.model, usage))
        self.assertEqual(spent, [(200, 120, 20)] * 3, "two requests in each turn")
        self.assertEqual(costs, costs[:1] * 3)


class Codex(RealCli, unittest.TestCase):
    tool = "codex"

    def env(self):
        (self.home / "config.toml").write_text(
            f'model_provider = "fake"\n[analytics]\nenabled = false\n[model_providers.fake]\nname = "fake"\nbase_url = "{self.fake.url}/v1"\n'
            'wire_api = "responses"\nenv_key = "FAKE_KEY"\nrequest_max_retries = 1\nstream_max_retries = 1\n')
        return {"CODEX_HOME": str(self.home), "FAKE_KEY": KEY}


class Grok(RealCli, unittest.TestCase):
    tool = "grok"

    def env(self):
        (self.home / "config.toml").write_text(f'[model.fake]\nmodel = "fake"\nbase_url = "{self.fake.url}/v1"\napi_key = "{KEY}"\ncontext_window = 200000\n')
        return {"GROK_HOME": str(self.home), "GROK_DISABLE_AUTOUPDATER": "1"}


class Copilot(RealCli, unittest.TestCase):
    tool = "copilot"

    def env(self):
        return {"COPILOT_HOME": str(self.home), "COPILOT_OFFLINE": "true", "COPILOT_PROVIDER_BASE_URL": f"{self.fake.url}/v1",
                "COPILOT_PROVIDER_API_KEY": KEY, "COPILOT_MODEL": "fake"}


class Claude(RealCli, unittest.TestCase):
    tool, model = "claude", "sonnet"

    def test_it_has_no_tools_that_leave_its_task(self):
        self.turn(f"REPLY {self.REPLY}")
        names = {t["name"] for r in self.fake.requests for t in r["body"].get("tools") or []}
        self.assertIn("Edit", names)
        self.assertFalse(names & {"SendMessage", "CronCreate", "EnterWorktree", "RemoteTrigger", "ScheduleWakeup"}, names)

    def env(self):
        return {"CLAUDE_CONFIG_DIR": str(self.home), "ANTHROPIC_BASE_URL": self.fake.url, "ANTHROPIC_API_KEY": KEY}


class OpenCode(RealCli, unittest.TestCase):
    tool, model = "opencode", "fake/fake"

    def env(self):
        folder = self.home / "opencode"
        folder.mkdir(exist_ok=True)
        (folder / "opencode.json").write_text(json.dumps({"provider": {"fake": {
            "npm": "@ai-sdk/openai-compatible", "options": {"baseURL": f"{self.fake.url}/v1", "apiKey": KEY}, "models": {"fake": {}}}}}))
        return {"XDG_CONFIG_HOME": str(self.home), "XDG_DATA_HOME": str(self.home / "data"),
                "XDG_STATE_HOME": str(self.home / "state"), "XDG_CACHE_HOME": str(self.home / "cache")}

    def test_a_used_up_quota_is_noticed_at_once(self):
        self.fake.refuse = "Free usage limit reached"
        result = invoke.invoke("opencode", invoke.Turn("hola", self.work, model=self.model, timeout_s=80), env=self.env())
        self.assertEqual(result.error_kind, "quota")
        self.assertLess(result.duration_s, 40)


if __name__ == "__main__":
    unittest.main()
