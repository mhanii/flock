"""The packs for code that come with Flock: small guides that nobody gets without asking."""
from __future__ import annotations

import unittest
from unittest import mock

from flock.common import config, paths
from flock.control import engine
from flock.verify import packs
from tests.helpers import TeamTest, task


class CodePacks(TeamTest):
    def test_the_code_packs_come_only_when_asked_and_stay_out_of_interfaces(self):
        found = packs.available()
        for name in ("lean", "debug"):
            folder, manifest = found[name]
            self.assertFalse(manifest["suggested"])
            self.assertEqual(manifest["applies_to"], [], "only the planner or a person gives it to a task")
            self.assertIn("MIT License", (folder / "LICENSE").read_text(encoding="utf-8"))
            self.assertLess(len((folder / manifest["rules"]).read_text(encoding="utf-8")), 3300, "agents do worse with long guides")
        config.update(paths.user_config(), {"packs": {"lean": "on", "debug": "on", "frontend": "light"}})
        self.session.config = config.load(self.repo)
        eng = engine.Engine(self.repo, self.session.config, self.store, mock.Mock())

        def used(**spec):
            return [p.id for p in eng.packs if eng._uses(p, task("a", **spec))]
        self.assertEqual(used(scope=["a.py"]), [])
        self.assertEqual(used(scope=["a.py"], packs=["lean"]), ["lean"])
        self.assertEqual(used(scope=["a.html"], packs=["lean"]), ["frontend"])
        self.assertEqual(used(scope=["a.py"], packs=["lean", "debug"]), ["debug"])


if __name__ == "__main__":
    unittest.main()
