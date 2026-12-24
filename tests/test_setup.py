"""The setup wizard, the menus and the optional hook, without a terminal or real accounts."""
from __future__ import annotations

import io as stdio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from flock.budget.quota import Quota
from flock.common import config, git, paths, ui
from flock.guards import hooks
from flock.setup import detect, wizard
from flock.verify import packs
from tests.helpers import TeamTest

ROOT = Path(__file__).resolve().parents[1]


class Menus(unittest.TestCase):
    def press(self, keys, many=False, chosen=()):
        feed = iter(keys)
        with mock.patch.object(ui, "_key", lambda: next(feed)), redirect_stdout(stdio.StringIO()):
            return ui._menu("Título", [("a", ""), ("b", "pista"), ("c", "")], set(chosen), many, 0)

    def test_arrows_space_and_enter(self):
        self.assertEqual(self.press(["down", "enter"]), {1})
        self.assertEqual(self.press(["up", "enter"]), {2})
        self.assertEqual(self.press(["space", "down", "space", "enter"], many=True, chosen={0}), {1})


class Wizard(TeamTest):
    """Answers are scripted by the text of each question, so the order of the steps can change."""

    def run_wizard(self, selects=None, multi=None, asks=None, confirms=None):
        def find(table, title, default):
            return next((v for k, v in (table or {}).items() if k in title), default)

        found = {"codex": {"tool": "codex"}, "copia": {"tool": "mock"}}
        snapshot = {n: {"account": n, "error": "", "windows": [], "models": ["m-1", "m-2"]} for n in found}
        with mock.patch.multiple(detect, accounts=lambda: found, tools=lambda: {"codex": "x", "agy": None}), \
                mock.patch.object(wizard, "_probe", lambda accounts: {n: snapshot.get(n, {**snapshot["copia"], "account": n}) for n in accounts}), \
                mock.patch.object(wizard, "SKILL_TARGETS", {}), \
                mock.patch.object(ui, "select", lambda title, options, default=0: find(selects, title, default)), \
                mock.patch.object(ui, "multiselect", lambda title, options, chosen=frozenset(): find(multi, title, sorted(chosen))), \
                mock.patch.object(ui, "ask", lambda text, default="": find(asks, text, default)), \
                mock.patch.object(ui, "confirm", lambda text, default=True: find(confirms, text, False)), redirect_stdout(stdio.StringIO()):
            wizard.run()
        return config.read(paths.user_config())

    def setUp(self):
        super().setUp()
        paths.user_config().unlink()

    def test_defaults(self):
        data = self.run_wizard(selects={packs_title(): 99})
        self.assertEqual(data["routes"]["default"], ["codex/m-1@medium", "copia/m-1@medium"])
        self.assertEqual((data["autonomy"]["level"], data["permissions"], data["roles"]), ("L1", "auto", {}))
        config.load()

    def test_manual_quota_roles_and_order(self):
        data = self.run_wizard(
            selects={"cómo se controla": 1, "cómo se controla su cuota": 1, "Qué modelos": 1, "primero": 1, "Modelo para": 0, packs_title(): 99,
                     "¿Cómo se controla": 1},
            multi={"Qué roles": [0]}, confirms={"Usar roles": True}, asks={"Porcentaje": "40", "Tokens totales": "1.000.000"})
        self.assertEqual(data["accounts"]["codex"]["quota"], "manual")
        window = data["accounts"]["codex"]["windows"][0]
        self.assertEqual((window["used_pct"], window["limit_tokens"]), (40, 1_000_000))
        self.assertEqual([r.partition("/")[0] for r in data["routes"]["default"]], ["copia", "codex"])
        self.assertEqual(len(data["roles"]), 1)
        quota = Quota(config.load())
        self.addCleanup(quota.close)
        self.assertEqual(quota.windows("codex")[0]["used_pct"], 40)


def packs_title() -> str:
    found = packs.available()
    return next(iter(found.values()))[1]["title"] if found else "sin packs"


class Hook(TeamTest):
    def test_blocks_secrets_and_keeps_other_hooks(self):
        hooks.install(self.repo)
        (self.repo / "k.py").write_text("k = 'ghp_" + "a" * 30 + "'\n")
        git.run(self.repo, "add", ".")
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        done = subprocess.run(["git", "commit", "-m", "x"], cwd=self.repo, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("token de GitHub", done.stderr)
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 0\n")
        self.assertIn("propio", hooks.install(self.repo))
        self.assertEqual(hook.read_text(), "#!/bin/sh\nexit 0\n")


class PackContract(TeamTest):
    """A made-up pack, so the contract is tested even without the bundled ones."""

    def test_rules_context_prepare_and_gate(self):
        folder = paths.user_home() / "packs" / "demo"
        folder.mkdir(parents=True)
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "demo", "version": "1", "title": "Demo", "description": "d", "applies_to": ["*.demo"], "rules": "R.md",
            "protected_files": ["GUIA.md"], "variants": {"x": {"title": "X", "gates": ["demo:check"]}}, "default_variant": "x",
            "hooks": {"prepare": ["{python}", "{pack}/p.py", "prepare"], "context": ["{python}", "{pack}/p.py", "context"]},
            "gates": [{"id": "demo:check", "stage": "deterministic", "command": ["{python}", "{pack}/p.py", "check", "{changed_file}"]}]}))
        (folder / "R.md").write_text("Rule of the demo pack")
        (folder / "p.py").write_text(
            "import sys, json, pathlib\nfrom flock.common import gate\n"
            "if sys.argv[1] == 'prepare': pathlib.Path('GUIA.md').write_text('guia')\n"
            "elif sys.argv[1] == 'context': print('Context of the demo pack')\n"
            "else:\n    bad = 'malo' in pathlib.Path('a.demo').read_text()\n"
            "    raise SystemExit(gate.emit(gate.result('demo:check', 'FAIL' if bad else 'PASS', issues=[gate.issue('r', 'es malo')] if bad else [])))\n")
        config.update(paths.user_config(), {"packs": {"demo": "x"}})
        self.session.config = config.load(self.repo)
        from tests.helpers import plan, reply, task
        self.agents(
            {"match": "es malo", "write": {"a.demo": "bueno"}, "reply": reply()},
            {"match": "Rule of the demo pack.*FLOCK DYNAMIC.*Context of the demo pack", "write": {"a.demo": "malo", "GUIA.md": "otra"}, "reply": reply()})
        self.session.start("x", plan=plan(task("a", scope=["a.demo"])))
        self.start_engine()
        self.question("merge")
        self.assertEqual((self.on_branch("a.demo"), self.on_branch("GUIA.md")), ("bueno", "guia"))


class Installed(unittest.TestCase):
    def test_the_wheel_carries_its_data(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        for name in ("packs", "roles", "schemas", "dashboard", "skills"):
            self.assertIn(f'"{name}" = "flock/_data/{name}"', text)

    @unittest.skipUnless(shutil.which("sh") and os.name != "nt", "POSIX only")
    def test_install_script_syntax(self):
        self.assertEqual(subprocess.run(["sh", "-n", str(ROOT / "install.sh")]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
