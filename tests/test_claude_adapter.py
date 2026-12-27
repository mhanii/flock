"""Claude Code: what its stream and its /usage screen say. Shapes seen with 2.1.358 against tests/fake_model.py."""
from __future__ import annotations

import json
import unittest

from flock.adapters import streams
from flock.budget import probes
from flock.common import io


def said(text, *, inside=None, model="claude-sonnet-5-6", tokens=100):
    """A message of the conversation or, with `inside`, of one of its own subagents."""
    return {"type": "assistant", "parent_tool_use_id": inside, "message": {
        "id": f"{text}{inside}", "model": model, "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": tokens, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 1}}}


def ended(text, status=None):
    return {"type": "result", "subtype": "success", "is_error": bool(status), "api_error_status": status, "result": text,
            "usage": {"input_tokens": 1, "output_tokens": 1}}


def limit(status, kind=None, resets=None):
    return {"type": "rate_limit_event", "rate_limit_info": {"status": status, **({"rateLimitType": kind, "resetsAt": resets} if kind else {})}}


def parse(*events):
    parser = streams.PARSERS["claude"]()
    for e in events:
        parser.feed(json.dumps(e))
    return parser.finish()


class Stream(unittest.TestCase):
    def test_a_subagent_with_quota_does_not_hide_until_when_the_limit_lasts(self):
        """Sonnet is used up, and its subagent goes on with Haiku. The account came back in a minute instead of in days."""
        out = parse(limit("allowed", "five_hour", 100), limit("rejected", "seven_day_sonnet", 900), limit("allowed", "five_hour", 100),
                    ended("You've hit your Sonnet limit", 429))
        self.assertEqual(out.resets_at, 900)

    def test_a_limit_that_ended_is_forgotten(self):
        self.assertIsNone(parse(limit("rejected", "five_hour", 100), limit("allowed", "five_hour", 900)).resets_at)
        self.assertIsNone(parse(limit("rejected", "five_hour", 100), limit("rejected")).resets_at, "too many requests at once, which has no date")

    def test_an_error_that_a_later_turn_overcame_does_not_count(self):
        """When a background subagent ends, Claude Code goes on by itself and prints a second result."""
        out = parse(ended("API Error: 529 Overloaded", 529), ended("final answer"))
        self.assertEqual((out.text, out.error, out.status), ("final answer", "", 0))
        self.assertEqual(parse(ended("waiting"), ended("API Error: 529 Overloaded", 529)).status, 529, "but the last one does")

    def test_only_the_conversation_itself_says_how_long_it_is(self):
        """After a limit it said 0, and a very long conversation was never started afresh."""
        refused = said("You've hit your weekly limit", model="<synthetic>", tokens=0)
        out = parse(said("working", tokens=150_000), said("found it", inside="toolu_1", tokens=20_000), refused)
        self.assertEqual(out.usage.context_tokens, 150_000)

    def test_the_words_of_a_subagent_are_not_the_answer(self):
        self.assertEqual(parse(said("mine"), said("found it", inside="toolu_1"), ended("")).text, "mine")


class UsageScreen(unittest.TestCase):
    def test_a_reset_next_year_says_its_year(self):
        """In the last days of December the weekly limit had no date: used up, it was tried every 15 minutes and never emptied."""
        now = io.parse_iso("2026-12-27T16:00:00Z")
        text = ("Current session: 69% used · resets Dec 27, 11:50pm (UTC)\n"
                "Current week (all models): 72% used · resets Jan 1, 2027, 1am (UTC)\n")
        self.assertEqual([w["resets_at"] for w in probes._claude_windows(text, now)],
                         [io.parse_iso("2026-12-27T23:50:00Z"), io.parse_iso("2027-01-01T01:00:00Z")])
