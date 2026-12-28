"""Accounts, limits and routes: what goes wrong with real people, several processes and odd settings."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from flock.adapters.streams import Usage
from flock.budget import pricing, probes, routing
from flock.budget.quota import Quota
from flock.budget.routing import Router
from flock.cli import main
from flock.common import config, io, paths
from flock.setup import detect, menu
from tests.helpers import TeamTest


class Limits(unittest.TestCase):
    """One database and the accounts that each test needs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "q.db"

    def open(self, **accounts) -> Quota:
        quota = Quota(config.merge(config.DEFAULTS, {"accounts": accounts}), self.path)
        self.addCleanup(quota.close)
        return quota


def problems(text: str) -> list[str]:
    return config.validate(config.merge(config.DEFAULTS, config.tomllib.loads(text)))


class RouteNames(TeamTest):
    def test_an_account_with_effort_and_no_model_is_a_route(self):
        accounts = {"accounts": {"grok": {"tool": "grok"}}}
        written = menu.suggested("grok", accounts["accounts"]["grok"], [])
        self.assertEqual(written, "grok@medium", "this is what Flock itself writes when the CLI does not list its models")
        route = routing.parse(written, accounts)
        self.assertEqual((route.account, route.model, route.effort), ("grok", "", "medium"))

    def test_a_route_that_cannot_be_read_is_said_when_loading(self):
        self.assertIn("a@altísimo", " ".join(problems('[accounts.a]\ntool = "mock"\n[work.general]\nnormal = ["a@altísimo"]')))
        self.assertEqual(problems('[accounts.a]\ntool = "mock"\n[work.general]\nnormal = ["a@high", "a", "a/x@max"]'), [])

    def test_an_account_name_that_no_route_can_have_is_refused(self):
        before = paths.user_config().read_text(encoding="utf-8")
        for name in ("ana@trabajo", "ana/trabajo", "ana trabajo"):
            with mock.patch("sys.stderr"):
                self.assertEqual(main(["accounts", "add", name, "--tool", "codex"]), 1, name)
        self.assertEqual(paths.user_config().read_text(encoding="utf-8"), before)
        config.load()


class SettingsOfAccounts(unittest.TestCase):
    def test_a_wrong_value_is_explained_and_does_not_crash(self):
        manual = '[accounts.a]\ntool = "mock"\nquota = "manual"\nwindows = '
        for text, part in (('[accounts.a]\ntool = "mock"\nuse_up_to = "80"', "accounts.a.use_up_to"),
                           ('[accounts.a]\ntool = "mock"\nmax_parallel = "dos"', "accounts.a.max_parallel"),
                           ('[accounts.a]\ntool = "mock"\nmax_parallel = 0', "accounts.a.max_parallel"),
                           ('[accounts.a]\ntool = "mock"\nenabled = "no"', "accounts.a.enabled"),
                           (manual + '{name = "x"}', "accounts.a.windows"),
                           (manual + '[{name = "x", used_pct = "40%"}]', "accounts.a.windows: used_pct"),
                           (manual + '[{name = "x", hours = "5h"}]', "accounts.a.windows: hours"),
                           (manual + '[{name = "x", limit_tokens = "2M"}]', "accounts.a.windows: limit_tokens"),
                           (manual + '[{name = "x", used_pct = 95, resets_at = "el viernes"}]', "accounts.a.windows: resets_at"),
                           ('[pricing]\nx = 3', "pricing.x"),
                           ('[pricing.x]\ninput_per_1m = "3"', "pricing.x.input_per_1m"),
                           ('[accounts.a]\ntool = "mock"\n[work.docs]\nnormal = ["a"]\nonly = "no"', "work.docs.only")):
            with self.subTest(text):
                self.assertTrue(any(p.startswith(part) for p in problems(text)), problems(text))

    def test_what_flock_itself_writes_is_valid(self):
        self.assertEqual(problems('[accounts.a]\ntool = "mock"\nquota = "manual"\nmax_parallel = 2\nuse_up_to = 80.0\n[[accounts.a.windows]]\n'
                                  'name = "5h"\npool = "default"\nused_pct = 40.0\nhours = 5.0\nlimit_tokens = 1000\n'
                                  'set_at = "2026-12-27T10:00:00Z"\nresets_at = 2026-12-27T12:00:00Z\n[pricing.x]\noutput_per_1m = 3'), [])


class TypedLimits(TeamTest):
    def set(self, *args) -> dict:
        with mock.patch("builtins.print"):
            self.assertEqual(main(["quota", "set", "uno", "--window", "semana", "--mode", "manual", *args]), 0)
        return self.window()

    def window(self) -> dict:
        quota = Quota(config.load())
        try:
            return quota.windows("uno")[0]
        finally:
            quota.close()

    def spend(self, tokens: int) -> None:
        quota = Quota(config.load())
        quota.record_usage("uno", "default", "mock", "p", tokens, 0, 0, 0)
        quota.close()

    def age(self, seconds: float) -> None:
        """As if everything had been typed this long ago."""
        data = config.read(paths.user_config())
        for w in data["accounts"]["uno"]["windows"]:
            for key in ("set_at", "resets_at"):
                if key in w:
                    w[key] = io.iso(io.parse_iso(w[key]) - seconds)
        config.save(paths.user_config(), data)

    def test_what_is_typed_after_the_reset_counts(self):
        for hours in ((), ("--hours", "168")):
            self.set("--used", "40", "--resets", "3d", *hours)
            self.age(4 * 86400)
            self.assertEqual(self.window()["used_pct"], 0)
            self.assertEqual(self.set("--used", "95")["used_pct"], 95)

    def test_changing_something_else_does_not_forget_what_was_spent(self):
        self.set("--used", "40", "--resets", "3d", "--limit-tokens", "1000")
        self.age(3600)
        self.spend(300)
        self.assertEqual(self.set("--hours", "168")["used_pct"], 70)
        self.assertEqual(self.set("--limit-tokens", "2000")["used_pct"], 55)

    def test_what_was_typed_for_the_last_cycle_does_not_come_back(self):
        self.set("--used", "95", "--resets", "3d", "--hours", "168")
        self.age(4 * 86400)
        self.assertEqual(self.set("--resets", "5d")["used_pct"], 0)


class Breaker(Limits):
    def wait(self, quota: Quota) -> float:
        return quota.check("a", "default")[1] - time.time()

    def test_agents_that_hit_the_same_limit_together_count_once(self):
        quota = self.open(a={"tool": "mock"})
        for _ in range(4):
            quota.trip("a", "default", "429")
        self.assertLess(self.wait(quota), 61)

    def test_an_error_without_a_time_does_not_shorten_what_the_provider_said(self):
        quota = self.open(a={"tool": "mock"})
        quota.trip("a", "default", "vuelve en 5 h", 5 * 3600)
        quota.trip("a", "default", "429")
        self.assertGreater(self.wait(quota), 4.9 * 3600)

    def test_a_turn_that_was_already_going_does_not_lift_the_pause(self):
        quota = self.open(a={"tool": "mock"})
        until = quota.trip("a", "default", "vuelve en 5 h", 5 * 3600)
        quota.reset_breaker("a", "default")
        self.assertFalse(quota.check("a", "default")[0])
        with mock.patch("flock.budget.quota.time.time", return_value=until + 1):
            quota.reset_breaker("a", "default")
        self.assertEqual(quota._all("SELECT * FROM breaker"), [])

    def test_failures_in_a_row_wait_longer_but_old_ones_are_forgotten(self):
        quota, now = self.open(a={"tool": "mock"}), time.time()
        for expected in (60, 120, 240, 480):
            with mock.patch("flock.budget.quota.time.time", return_value=now):
                until = quota.trip("a", "default", "429")
            self.assertAlmostEqual(until - now, expected)
            now = until + 1
        with mock.patch("flock.budget.quota.time.time", return_value=now + 7 * 86400):
            self.assertAlmostEqual(quota.trip("a", "default", "429") - now - 7 * 86400, 60)

    def test_a_reset_time_that_has_passed_is_not_a_reason_to_insist(self):
        quota = self.open(a={"tool": "mock"})
        self.assertGreater(quota.trip("a", "default", "429", -600) - time.time(), 50)


class Readings(Limits):
    def test_two_limits_without_a_length_do_not_block_the_database(self):
        """Codex says windowDurationMins: number | null (codex app-server generate-ts, 0.180.0)."""
        quota = self.open(a={"tool": "codex"})
        rows = [{"pool": "default", "window": "0h", "used_pct": used, "resets_at": None} for used in (95.0, 10.0)]
        with mock.patch.object(probes, "probe", return_value=(rows, [])):
            self.assertEqual(probes.refresh(quota), {"a": ""})
        self.assertEqual(quota.windows("a")[0]["used_pct"], 95, "the fullest one decides")
        self.assertFalse(quota._db.in_transaction)

    def test_a_reading_that_cannot_be_saved_leaves_the_database_free(self):
        quota = self.open(a={"tool": "codex"})
        with self.assertRaises(sqlite3.Error):
            quota.record_windows("a", [{"pool": "default", "window": "5h", "used_pct": [], "resets_at": None}])
        self.assertTrue(quota.acquire("a", 1))


class FirstUse(Limits):
    def test_two_that_open_it_for_the_first_time_together(self):
        """SQLite does not wait for its lock when it changes the journal mode."""
        other = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.addCleanup(other.close)
        other.execute("CREATE TABLE x (y)")
        other.execute("BEGIN IMMEDIATE")
        other.execute("INSERT INTO x VALUES (1)")
        end = threading.Timer(0.5, other.execute, ("COMMIT",))
        end.start()
        self.addCleanup(end.join)
        self.assertTrue(self.open(a={"tool": "mock"}).acquire("a", 1))


class OldReadings(Limits):
    def test_an_old_reading_that_does_not_say_when_it_resets_does_not_block_for_ever(self):
        quota, now = self.open(a={"tool": "claude"}), time.time()
        quota.record_windows("a", [{"pool": "default", "window": "month", "used_pct": 100, "resets_at": None}], now=now)
        self.assertFalse(quota.check("a", "default", now=now + 60)[0])
        self.assertTrue(quota.check("a", "default", now=now + 86400)[0])
        quota.record_windows("a", [{"pool": "default", "window": "7d", "used_pct": 100, "resets_at": now + 2 * 86400}], now=now)
        self.assertFalse(quota.check("a", "default", now=now + 86400)[0], "this one still holds")

    def test_a_clock_that_was_ahead_does_not_stop_the_readings(self):
        quota = self.open(a={"tool": "mock"})
        with mock.patch("flock.budget.quota.time.time", return_value=time.time() + 7200):
            quota.record_probe("a")
        self.assertEqual(probes.refresh(quota), {"a": ""})


class OtherLogin(TeamTest):
    def test_the_limits_of_the_last_login_are_not_those_of_the_new_one(self):
        quota = Quota(config.load())
        self.addCleanup(quota.close)
        for account in ("uno", "dos"):
            quota.trip(account, "default", "429", 5 * 3600)
            quota.record_windows(account, [{"pool": "default", "window": "7d", "used_pct": 100, "resets_at": time.time() + 86400}])
        watch = config.Watch(config.load(), None)
        with mock.patch.object(detect, "sign_in", return_value=""), mock.patch("builtins.print"):
            self.assertEqual(main(["accounts", "login", "uno"]), 0)
        self.assertEqual([quota.check(a, "default")[0] for a in ("uno", "dos")], [True, False])
        self.assertTrue(watch.refresh(), "a supervisor that had set the account aside tries it again")


class TokensTyped(unittest.TestCase):
    def test_tokens_are_read_as_flock_writes_them(self):
        for typed, tokens in (("2M", 2_000_000), ("1,5 M", 1_500_000), ("500k", 500_000), ("200 mil", 200_000), ("2 millones", 2_000_000),
                              ("1.000.000", 1_000_000), ("2000000 tokens", 2_000_000), ("", None), ("ni idea", None)):
            answers = iter(["semana", "7d", typed])
            with mock.patch.object(menu.ui, "ask", side_effect=lambda *_: next(answers)), mock.patch("builtins.print"), \
                    mock.patch.object(menu.ui, "number", side_effect=[0, 168]), mock.patch.object(menu.ui, "confirm", return_value=False):
                self.assertEqual(menu.manual_windows("a")[0].get("limit_tokens"), tokens, typed)


class ChangeWhileReading(TeamTest):
    def test_the_settings_are_never_empty_while_they_change(self):
        seen = []

        class Watched(dict):
            def clear(self):
                super().clear()
                seen.append("accounts" in self)
        watch = config.Watch(Watched(config.load()), None)
        config.update(paths.user_config(), {"limits": {"max_parallel": 7}})
        os.utime(paths.user_config(), (1, 1))
        self.assertTrue(watch.refresh())
        self.assertEqual((watch.config["limits"]["max_parallel"], seen), (7, []), "an agent that reads them just then would fail")


class OwnPrices(unittest.TestCase):
    def test_a_price_changed_in_part_keeps_the_rest(self):
        usage = Usage(1_000_000, 0, 1_000_000)
        self.assertAlmostEqual(pricing.estimate("gpt-6-luna", usage, {"gpt-6-luna": {"output_per_1m": 0.6}}), 0.1 + 0.6)
        self.assertAlmostEqual(pricing.estimate("nuevo", usage, {"nuevo": {"output_per_1m": 1.0}}), 3 + 1)


class DatesInTheFile(TeamTest):
    def test_a_date_without_quotes_does_not_break_the_menu(self):
        with paths.user_config().open("a", encoding="utf-8") as file:
            file.write('\n[[accounts.uno.windows]]\nname = "semana"\nused_pct = 50\nresets_at = 2036-12-30T10:00:00+01:00\n')
        with mock.patch("builtins.print"):
            self.assertEqual(main(["accounts", "disable", "dos"]), 0)
        window = config.load()["accounts"]["uno"]["windows"][0]
        self.assertEqual(io.parse_iso(window["resets_at"]), io.parse_iso("2036-12-30T09:00:00Z"))


class AccountsRemoved(TeamTest):
    def test_removing_the_only_one_of_a_work_leaves_nothing_of_it(self):
        config.update(paths.user_config(), {"work": {"docs": {"normal": ["dos/mock"], "only": True}}})
        with mock.patch("builtins.print"):
            self.assertEqual(main(["accounts", "remove", "dos"]), 0)
            self.assertNotIn("docs", config.load()["work"], "the table would say that it waits for nobody")
            self.assertEqual(main(["prefer", "docs", "uno/mock"]), 0)
        self.assertNotIn("only", config.load()["work"]["docs"])


class Efforts(unittest.TestCase):
    def test_ultra_is_an_effort(self):
        """Codex 0.180.0 lists it for gpt-6.2-sol (app-server, model/list)."""
        accounts = {"accounts": {"codex": {"tool": "codex"}}}
        route = routing.parse("codex/gpt-6.2-sol@ultra", accounts)
        self.assertEqual((route.model, route.effort), ("gpt-6.2-sol", "ultra"))
        self.assertEqual(routing._stronger(route, []), route)
