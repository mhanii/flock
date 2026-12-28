"""Antigravity and Grok: what their quota, their models and their streams really look like.

Grok was seen with 1.0.116. Antigravity's formats come from its documentation and changelog.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from flock.adapters import invoke, registry, streams
from flock.budget import pricing, probes
from flock.budget.quota import Quota
from tests import fake_model, test_real_cli

GROK_MODELS = "{}\n\nDefault model: grok-4.6\n\nAvailable models:\n  * grok-4.6 (default)\n  - grok-4.5\n{}"
NO_USAGE = "Error: `grok usage` can't show your plan's usage here yet. Run /usage inside grok instead."
AGY_USAGE = json.dumps({"command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "buckets": [{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0, "reset_time": "2099-01-01T00:00:00Z"},
                                          {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0.7}]},
    {"name": "Claude and GPT models", "buckets": [{"id": "3p-weekly", "window": "weekly"}]}]}}})


@unittest.skipIf(os.name == "nt", "the pretend CLIs are shell scripts")
class Probes(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        patch = mock.patch.dict(os.environ, {"FLOCK_HOME": str(self.tmp / "home")})
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, tool: str, **says: tuple[int, str]) -> dict:
        """What Flock knows of the account after asking a CLI that answers {subcommand: (exit code, text)}."""
        cases = []
        for name, (code, text) in says.items():
            (self.tmp / f"{name}.txt").write_text(text, encoding="utf-8")
            cases.append(f'{name}) cat "{self.tmp}/{name}.txt"; exit {code};;')
        command = self.tmp / tool
        command.write_text(f'#!/bin/sh\ncase "$1" in\n{chr(10).join(cases)}\nesac\n')
        command.chmod(0o755)
        self.quota = Quota({"accounts": {"a": {"tool": tool, "command": str(command)}}, "quota": {"reserve_pct": 10}})
        self.addCleanup(self.quota.close)
        probes.refresh(self.quota)
        return self.quota.snapshot()[0]

    def test_grok_without_a_usage_command_still_says_its_models(self):
        """Its own guide says that this route never answers, so the account looked broken and had no models to choose."""
        seen = self.ask("grok", models=(0, GROK_MODELS.format("You are logged in with grok.com.", "")), usage=(1, NO_USAGE))
        self.assertEqual((seen["error"], seen["models"], seen["windows"]), ("", ["grok-4.6", "grok-4.5"], []))
        seen = self.ask("grok", models=(0, GROK_MODELS.format("You are logged in with grok.com.", "")), usage=(0, "Usage limits are managed by your team."))
        self.assertEqual(seen["error"], "")

    def test_grok_without_a_login_is_not_taken_for_a_good_account(self):
        """It lists models and ends well even then."""
        self.assertIn("grok login", self.ask("grok", models=(0, GROK_MODELS.format("You are not authenticated.", "")), usage=(1, NO_USAGE))["error"])

    def test_the_models_that_the_person_added_to_grok_can_be_used(self):
        self.ask("grok", models=(0, GROK_MODELS.format("Model 'kimi-k2' is using its own API key.", "  - kimi-k2\n  - local\n")), usage=(1, NO_USAGE))
        self.assertEqual(self.quota.models("a"), ["grok-4.6", "grok-4.5", "kimi-k2", "local"])
        self.assertTrue(self.quota.offers("a", "kimi-k2"))

    def test_the_quota_of_agy_is_kept_when_its_models_cannot_be_listed(self):
        seen = self.ask("agy", usage=(0, "warning: new version\n" + AGY_USAGE), models=(1, "Error: request timed out"))
        self.assertEqual([(w["pool"], w["window"], w["used_pct"]) for w in seen["windows"]], [("Gemini Models", "5h", 30.0), ("Gemini Models", "7d", 100.0)])
        self.assertFalse(self.quota.check("a", registry.pool_for("agy", "gemini-4-neon-high"))[0], "a used-up account is not called")
        self.assertTrue(self.quota.check("a", registry.pool_for("agy", "claude-opus-5-5-high"))[0])

    def test_agy_without_a_login_says_so_in_words(self):
        """The menu shows the first 70 characters, which were only braces and empty fields."""
        said = {"conversation_id": "", "status": "ERROR", "response": "", "error": "authentication required. Run 'agy' to log in, then retry.",
                "duration_seconds": 0.4, "num_turns": 0}
        self.assertTrue(self.ask("agy", usage=(1, json.dumps(said, indent=2)), models=(1, ""))["error"].startswith("authentication required"))


class GrokStream(unittest.TestCase):
    def result(self, *before: dict, **fields):
        parser = streams.PARSERS["grok"]()
        for event in (*before, {"type": "result", "is_error": False, "total_cost_usd": 0.0, "usage": {"input_tokens": 0, "output_tokens": 0}, "modelUsage": {}, **fields}):
            parser.feed(json.dumps(event))
        return parser.finish()

    def test_a_stopped_turn_counts_the_tokens_it_had_already_spent(self):
        """Stopped by Flock, Grok ends with a total of zeros."""
        spent = {"type": "assistant", "message": {"id": "msg_0", "content": [], "usage": {"input_tokens": 40, "cache_read_input_tokens": 60, "output_tokens": 10}}}
        usage = self.result(spent, is_error=True, stop_reason="cancelled", errors=["cancelled"]).usage
        self.assertEqual((usage.input_tokens, usage.cached_tokens, usage.output_tokens), (100, 60, 10))

    def test_the_code_of_a_refusal_is_read(self):
        """402 is an account without credit. Its words do not say so."""
        said = 'Internal error: {\n  "message": "API error (status 402 Payment Required): x",\n  "http_status": 402\n}'
        out = self.result(is_error=True, errors=[said])
        self.assertEqual(out.status, 402)
        self.assertIn("Payment Required", out.error)

    def test_prices_are_those_of_xai(self):
        usage = streams.Usage(input_tokens=2_000_000, cached_tokens=1_000_000, output_tokens=1_000_000)
        self.assertEqual([pricing.estimate(m, usage) for m in ("grok-4.7", "grok-4.6", "grok-4.5", "grok-4.3")], [8.5, 8.5, 8.3, 3.95])


class RealGrok(test_real_cli.Refused, test_real_cli.RealCli, unittest.TestCase):
    """With the real program, if it is installed."""
    tool, env = "grok", test_real_cli.Grok.env

    def test_an_account_without_credit_rests(self):
        self.assertEqual(self.refused("x", 402).error_kind, "quota")

    def test_a_turn_that_is_stopped_counts_its_tokens(self):
        turn = invoke.Turn("RUN sleep 60\nREPLY {}", self.work, model="fake", permission="bypass", timeout_s=8)
        done = invoke.invoke("grok", turn, env=self.env())
        self.assertEqual((done.error_kind, done.usage.input_tokens, done.usage.output_tokens), ("timeout", 100, 10))

    def test_the_real_cost_of_a_resumed_turn_is_kept(self):
        """Unlike Claude Code, Grok gives the cost of this run only. It was thrown away, and a guess took its place."""
        plain = fake_model._Handler._events

        def priced(handler, events):
            for _, data in events:
                if isinstance(data, dict) and data.get("usage"):
                    data["usage"]["cost_in_usd_ticks"] = 50_000_000
            plain(handler, events)
        with mock.patch.object(fake_model._Handler, "_events", priced):
            first = self.turn("WRITE a.txt TEXT hola\nREPLY {}")
            again = self.turn("WRITE b.txt TEXT hola\nREPLY {}", session_id=first.session_id)
        self.assertEqual((first.usage.cost_usd, again.usage.cost_usd), (0.01, 0.01))


# Their common cases already run in test_real_cli.
for _name in [n for n in dir(test_real_cli.RealCli) if n.startswith("test_")]:
    setattr(RealGrok, _name, None)

if __name__ == "__main__":
    unittest.main()
