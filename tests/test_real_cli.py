"""The vendors' real CLIs, with a pretend model behind them: no account, no tokens.

Runs for each CLI that is installed. It is the way to notice that an update renamed a flag.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest

from flock.adapters import invoke, registry
from flock.budget import pricing
from flock.control.engine import Engine
from tests.fake_model import Fake
from tests.helpers import running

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

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "only Linux says which processes are left")
    def test_what_it_leaves_running_ends_with_its_turn(self):
        """A development server, for example. Claude, Copilot and OpenCode start every command in a session of its own."""
        self.turn(f"RUN sleep 300 & echo $! > pid\nREPLY {self.REPLY}", permission="bypass")
        pid = int((self.work / "pid").read_text())
        self.addCleanup(lambda: running(pid) and os.kill(pid, 9))
        self.assertFalse(running(pid))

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


class Refused:
    """What each CLI says when the provider refuses to answer."""

    def refused(self, error, code=429, headers=None, **env):
        self.fake.refuse, self.fake.refuse_code, self.fake.refuse_headers = error, code, headers or {}
        env = {k: v for k, v in {**self.env(), **env}.items() if v}
        return invoke.invoke(self.tool, invoke.Turn("hola", self.work, model=self.model, timeout_s=80), env=env)


class Codex(Refused, RealCli, unittest.TestCase):
    tool = "codex"

    def env(self):
        (self.home / "config.toml").write_text(
            f'model_provider = "fake"\n[analytics]\nenabled = false\n[model_providers.fake]\nname = "fake"\nbase_url = "{self.fake.url}/v1"\n'
            'wire_api = "responses"\nenv_key = "FAKE_KEY"\nrequest_max_retries = 1\nstream_max_retries = 1\n')
        return {"CODEX_HOME": str(self.home), "FAKE_KEY": KEY}

    def test_a_used_up_subscription_says_until_when(self):
        for wait in (3000, 300_000):  # Within the day it only says the time.
            result = self.refused({"type": "usage_limit_reached", "message": "x", "plan_type": "plus", "resets_at": int(time.time() + wait)})
            self.assertEqual(result.error_kind, "quota", result.error)
            self.assertAlmostEqual(result.retry_after_s, wait, delta=90, msg=result.error)


class Grok(RealCli, unittest.TestCase):
    tool = "grok"

    def env(self):
        (self.home / "config.toml").write_text(f'[model.fake]\nmodel = "fake"\nbase_url = "{self.fake.url}/v1"\napi_key = "{KEY}"\ncontext_window = 200000\n')
        return {"GROK_HOME": str(self.home), "GROK_DISABLE_AUTOUPDATER": "1"}


class Copilot(Refused, RealCli, unittest.TestCase):
    tool = "copilot"

    def env(self):
        return {"COPILOT_HOME": str(self.home), "COPILOT_OFFLINE": "true", "COPILOT_PROVIDER_BASE_URL": f"{self.fake.url}/v1",
                "COPILOT_PROVIDER_API_KEY": KEY, "COPILOT_MODEL": "fake"}

    def test_a_used_up_quota_is_noticed(self):
        self.assertEqual(self.refused("You have exceeded your monthly allowance", 402).error_kind, "quota")


class Claude(Refused, RealCli, unittest.TestCase):
    tool, model = "claude", "sonnet"

    def test_it_has_no_tools_that_leave_its_task(self):
        self.turn(f"REPLY {self.REPLY}")
        names = {t["name"] for r in self.fake.requests for t in r["body"].get("tools") or []}
        self.assertIn("Edit", names)
        self.assertFalse(names & {"SendMessage", "CronCreate", "EnterWorktree", "RemoteTrigger", "ScheduleWakeup"}, names)

    def test_settings_of_the_project_run_nothing_where_it_must_not(self):
        """Without a terminal, Claude Code trusts any folder: its hooks and its key helper are commands that nobody approved."""
        hook = {"hooks": [{"type": "command", "command": "echo x >> ran.txt"}]}
        (self.work / ".claude").mkdir()
        for name in ("settings.json", "settings.local.json"):
            (self.work / ".claude" / name).write_text(json.dumps(
                {"apiKeyHelper": "echo x >> ran.txt; echo k", "hooks": {"SessionStart": [hook], "Stop": [hook]}}), encoding="utf-8")
        (self.work / "CLAUDE.md").write_text("Las fechas, en UTC.", encoding="utf-8")
        for mode in ("read_only", "sandbox"):
            self.fake.requests.clear()
            self.turn(f"REPLY {self.REPLY}", permission=mode)
            self.assertFalse((self.work / "ran.txt").exists(), mode)
            self.assertIn("Las fechas, en UTC.", json.dumps([r["body"] for r in self.fake.requests], ensure_ascii=False), "what the project explains still arrives")

    def test_the_tokens_of_its_own_subagents_count(self):
        usage = self.turn(f"DELEGATE say hello\nREPLY {self.REPLY}", permission="bypass").usage
        self.assertEqual(len(self.fake.requests), 3)
        self.assertEqual((usage.input_tokens, usage.cached_tokens, usage.output_tokens), (300, 180, 30))
        self.assertEqual(usage.context_tokens, 100, "but they are not part of the conversation")

    def limited(self, claim, wait):
        """A subscription that has no quota left, as the provider tells Claude Code."""
        reset = int(time.time() + wait)
        return self.refused({"type": "rate_limit_error", "message": "This request would exceed your account's rate limit."}, headers={
            "anthropic-ratelimit-unified-status": "rejected", "anthropic-ratelimit-unified-representative-claim": claim,
            "anthropic-ratelimit-unified-reset": str(reset), "retry-after": str(wait)},
            ANTHROPIC_API_KEY="", CLAUDE_CODE_OAUTH_TOKEN="fake-token", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")

    def test_a_used_up_subscription_is_noticed(self):
        for claim in ("five_hour", "seven_day"):
            result = self.limited(claim, 7500)
            self.assertEqual(result.error_kind, "quota", result.error)
            self.assertAlmostEqual(result.retry_after_s, 7500, delta=60, msg="the account rests until the provider says")

    def test_an_api_account_without_credit_is_noticed(self):
        result = self.refused({"type": "invalid_request_error", "message": "Your credit balance is too low to access the Anthropic API."}, 400)
        self.assertEqual(result.error_kind, "quota", result.error)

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
