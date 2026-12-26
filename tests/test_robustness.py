"""What can go wrong around a job: two supervisors, half-written jobs, broken output, a service that fails and forgotten reminders."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from flock.adapters import invoke, streams
from flock.budget.quota import Quota
from flock.common import config, git
from flock.control import mail
from flock.control.store import Store
from flock.verify import context
from tests.helpers import TeamTest, plan, reply, task


class Turns(unittest.TestCase):
    def test_a_wait_in_milliseconds_is_not_read_as_minutes(self):
        """OpenAI writes it like this. It used to stop the account for six hours."""
        self.assertAlmostEqual(invoke.retry_after("Rate limit reached. Please try again in 584ms."), 0.584)
        self.assertAlmostEqual(invoke.retry_after("try again in 1m 30.5s"), 90.5)
        self.assertEqual(invoke.retry_after("resets in 2 days 3 hours"), 183600)

    def test_an_event_that_cannot_be_read_does_not_hang_the_agent(self):
        """Nobody empties the pipe if the reader dies, so the agent stops writing and waits until the time limit."""
        def broken(step):
            raise RuntimeError("database is locked")
        with tempfile.TemporaryDirectory() as tmp:
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), schema="worker_reply", timeout_s=20), on_step=broken)
        self.assertEqual((done.ok, done.data["status"]), (True, "done"))

    def test_output_that_cannot_be_read_at_all_is_an_error_and_not_an_empty_success(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(streams.Codex, "event", side_effect=KeyError("item")):
            done = invoke.invoke("mock", invoke.Turn("Task: a", Path(tmp), timeout_s=20))
        self.assertEqual((done.ok, done.error_kind), (False, "unknown"))
        self.assertIn("KeyError", done.error)


class Starting(TeamTest):
    def test_a_job_appears_whole_or_not_at_all(self):
        """A supervisor that is still alive looks every quarter of a second. One without tasks looked finished to it."""
        seen, other, add = [], Store(self.repo), self.store.add_task
        self.addCleanup(other.close)

        def slow(*args, **more):
            seen.append(other.active_run())
            return add(*args, **more)
        with mock.patch.object(self.store, "add_task", slow):
            self.session.start("x", plan=plan(task("a"), task("b")), rounds=3)
        self.assertEqual(seen, [None, None])
        self.assertIsNotNone(other.active_run())


class Service(TeamTest):

    def test_a_tiny_wait_is_not_a_storm_of_retries(self):
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        self.assertGreater(quota.trip("uno", "default", "429", 0.2) - time.time(), 3)
