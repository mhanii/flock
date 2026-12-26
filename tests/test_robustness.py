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


class Service(TeamTest):

    def test_a_tiny_wait_is_not_a_storm_of_retries(self):
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        self.assertGreater(quota.trip("uno", "default", "429", 0.2) - time.time(), 3)
