"""Codex: what its older versions and its app-server say. Formats seen with 0.179.0 and 0.180.0."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import unittest

from flock.adapters import registry
from flock.budget import probes
from flock.common import proc
from tests import test_real_cli


@unittest.skipIf(os.name == "nt", "the pretend CLI is a shell script")
class Versions(unittest.TestCase):
    def argv(self, version: str) -> list[str]:
        folder = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        command = folder / "codex"
        command.write_text(f"#!/bin/sh\necho 'WARNING: 1 thing'\necho '{version}'\n")
        command.chmod(0o755)
        manifest = registry.for_installed(registry.get("codex"), str(command))
        return registry.build_argv(manifest, "codex", permission="auto", values={"effort": "medium"}, images=[])

    def test_effort_is_written_as_each_version_understands_it(self):
        """--effort appeared in 0.180. Before, Codex ended with «unexpected argument»."""
        for version in ("codex-cli 0.180.0", "codex-cli 0.181.0-alpha.2", "codex-cli 1.0.0", "unknown"):
            self.assertIn("--effort", self.argv(version), version)
        for version in ("codex-cli 0.179.0", "codex-cli 0.99.1"):
            argv = self.argv(version)
            self.assertNotIn("--effort", argv, version)
            self.assertIn("model_reasoning_effort=medium", argv, version)


class RealCodex(test_real_cli.RealCli, unittest.TestCase):
    tool, env = "codex", test_real_cli.Codex.env

    def test_the_effort_arrives(self):
        self.turn("REPLY {}", effort="high")
        self.assertEqual([r["body"]["reasoning"]["effort"] for r in self.fake.requests if r["body"].get("reasoning")][:1], ["high"])


    def ask(self) -> tuple[list, list]:
        blocked = {"CODEX_HOME": str(self.home), "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}  # Nothing leaves this computer.
        return probes.codex_app_server(registry.find_command("codex"), proc.clean_env(blocked))

    def test_an_account_that_pays_by_key_has_models_and_no_limits(self):
        """It looked broken in `flk quota` and `flk doctor`, and had no models to choose."""
        (self.home / "auth.json").write_text('{"auth_mode": "apikey", "OPENAI_API_KEY": "fake-key"}')
        rows, models = self.ask()
        self.assertEqual(rows, [])
        self.assertTrue(models)

    def test_an_account_without_a_session_says_what_to_do(self):
        with self.assertRaisesRegex(probes.ProbeError, "codex login"):
            self.ask()


for _name in [n for n in dir(test_real_cli.RealCli) if n.startswith("test_")]:  # They already run in test_real_cli.
    setattr(RealCodex, _name, None)

if __name__ == "__main__":
    unittest.main()
