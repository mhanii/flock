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
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from flock import cli
from flock.budget.quota import Quota
from flock.common import config, git, paths, proc, ui
from flock.control import engine
from flock.guards import hooks
from flock.setup import detect, menu
from flock.verify import packs
from tests.helpers import TeamTest

ROOT = Path(__file__).resolve().parents[1]


UP, DOWN, SPACE, ENTER, BACK = "up", "down", "space", "enter", "back"


class Menus(unittest.TestCase):
    def press(self, *keys, **options):
        feed = iter(keys)
        with mock.patch.object(ui, "_key", lambda: next(feed)), redirect_stdout(stdio.StringIO()):
            return ui._menu("Título", [("a", ""), ("b", "pista"), ("c", "")], **options)

    def test_keys(self):
        self.assertEqual(self.press(DOWN, ENTER), [1])
        self.assertEqual(self.press(UP, ENTER), [2])
        self.assertEqual(self.press(SPACE, DOWN, SPACE, ENTER, mode="many", chosen=[0]), [1])
        self.assertEqual(self.press(DOWN, DOWN, SPACE, UP, UP, SPACE, ENTER, mode="order"), [2, 0], "the order of marking is the priority")
        self.assertIsNone(self.press(DOWN, BACK, back=True))
        self.assertEqual(self.press(BACK, ENTER), [0], "without a way back, Esc does nothing")
        self.assertEqual(self.press(UP, ENTER, mode="order", chosen=[0], actions={2}), [2])

    def test_a_small_terminal_scrolls(self):
        rows = [(f"opción {n}", "x" * 300) for n in range(40)]
        out, feed = stdio.StringIO(), iter([UP, ENTER])
        with mock.patch.object(ui, "_key", lambda: next(feed)), mock.patch.object(ui.shutil, "get_terminal_size", lambda: os.terminal_size((40, 12))), \
                redirect_stdout(out):
            self.assertEqual(ui._menu("T", rows), [39])
        self.assertLess(max(len(line) for line in out.getvalue().replace("\r", "").split("\n")), 80)


class Config(TeamTest):
    """The real menus, driven by keys, with two pretend accounts."""

    FOUND = {"codex-1": {"tool": "codex"}, "agy": {"tool": "agy"}}
    MODELS = {"codex-1": ["gpt-6-luna", "gpt-6-astra"], "agy": ["gemini-4-neon-high", "gemini-4-neon-medium"], "codex-2": ["gpt-6-luna"]}

    def setUp(self):
        super().setUp()
        paths.user_config().unlink()

    def drive(self, *keys, inputs=(), section=None, found=None):
        feed, typed, out = iter(keys), iter(inputs), stdio.StringIO()

        def snapshot(accounts, max_age_s=0, only=None):
            return {n: {"account": n, "error": "", "windows": [], "models": self.MODELS.get(n, [])} for n in accounts if not only or n in only}
        with mock.patch.multiple(ui, _key=lambda: next(feed), interactive=lambda: True, _color=lambda: True), \
                mock.patch.multiple(detect, accounts=lambda: self.FOUND if found is None else found, login=lambda account: 0, _status=lambda account: None,
                                    tools=lambda: {"codex": "x", "agy": "x", "claude": None}), \
                mock.patch.object(menu, "snapshot", snapshot), mock.patch.object(packs, "available", lambda root=None: {}), \
                mock.patch("builtins.input", lambda prompt="": next(typed)), redirect_stdout(out):
            menu.run(section)
        self.assertEqual(list(feed), [], "every key was used")
        self.text = out.getvalue()
        config.load()
        return config.read(paths.user_config())

    TOUR = [ENTER,                       # both accounts are marked
            ENTER, ENTER,                # suggested order, save
            ENTER,                       # nobody special
            ENTER]                       # L1

    def test_the_tour_with_enter_only(self):
        data = self.drive(*self.TOUR, inputs=["n"])
        self.assertEqual(data["work"], {"general": {"normal": ["codex-1/gpt-6-luna@medium", "agy/gemini-4-neon-medium"]}})
        self.assertEqual(data["autonomy"]["level"], "L1")

    def test_the_tour_with_a_model_for_hard_frontend(self):
        data = self.drive(
            ENTER,
            SPACE, SPACE, ENTER, ENTER,                  # codex-1 leaves and comes back in second place
            SPACE, ENTER,                                # Frontend
            DOWN, ENTER,                                 # only for hard work
            DOWN, SPACE, ENTER, ENTER,                   # agy, with its strongest model
            ENTER, inputs=["n"])
        self.assertEqual(data["work"]["general"]["normal"], ["agy/gemini-4-neon-medium", "codex-1/gpt-6-luna@medium"])
        self.assertEqual(data["work"]["frontend"], {"advanced": ["agy/gemini-4-neon-high"]})
        self.assertIn("Ahora mismo lo haría agy/gemini-4-neon-high", self.text)

    def test_automatic_setup_keeps_what_was_written_by_hand(self):
        config.save(paths.user_config(), {"accounts": {"uno": {"tool": "mock"}}, "autonomy": {"level": "L2", "size": "full"}})
        with mock.patch.object(detect, "accounts", lambda: {}), redirect_stdout(stdio.StringIO()):
            menu.automatic(level="L3", permission=None, chosen_packs={}, only=None)
        self.assertEqual(config.read(paths.user_config())["autonomy"], {"level": "L3", "size": "full"})

    def test_automatic_setup_gives_work_to_a_new_account(self):
        config.save(paths.user_config(), {"accounts": {"uno": {"tool": "mock"}, "fuera": {"tool": "mock"}}, "work": {"general": {"normal": ["uno/mock"]}}})
        with mock.patch.object(detect, "accounts", lambda: {"dos": {"tool": "mock"}}), redirect_stdout(stdio.StringIO()):
            menu.automatic(level=None, permission=None, chosen_packs={}, only=None)
        order = [r.partition("/")[0] for r in config.read(paths.user_config())["work"]["general"]["normal"]]
        self.assertEqual(order, ["uno", "dos"], "and who was left out on purpose stays out")

    def test_the_table_says_who_reviews_when_nobody_was_chosen(self):
        row = next(line for line in menu.work_table(config.DEFAULTS).splitlines() if line.startswith("Revisar"))
        self.assertIn("otro proveedor", row)
        self.assertNotIn("como General", row)

    def test_change_one_thing_and_leave_the_rest(self):
        before = self.drive(*self.TOUR, inputs=["n"])
        after = self.drive(DOWN, DOWN, ENTER, DOWN, ENTER, BACK)     # Autonomía -> L2, out
        self.assertEqual(after, {**before, "autonomy": {"level": "L2"}})
        self.assertEqual(self.drive(DOWN, DOWN, ENTER, DOWN, BACK, BACK), after, "Esc saves nothing")

    def test_another_model_and_only(self):
        self.drive(*self.TOUR, inputs=["n"])
        data = self.drive(DOWN, DOWN, ENTER,                         # Backend
                          ENTER,                                     # normal
                          DOWN, DOWN, ENTER,                         # another model...
                          ENTER, DOWN, ENTER, DOWN, DOWN, ENTER,     # codex-1, astra; effort from medium wraps to low
                          ENTER, ENTER,                              # keep, save
                          DOWN, DOWN, ENTER, BACK, BACK, section="preferencias")
        self.assertEqual(data["work"]["backend"], {"normal": ["codex-1/gpt-6-astra@low"], "only": True})
        data = self.drive(DOWN, DOWN, ENTER, UP, ENTER, BACK, BACK, section="preferencias")
        self.assertNotIn("backend", data["work"])

    def test_add_an_account_and_limit_it(self):
        self.drive(*self.TOUR, inputs=["n"])
        with mock.patch.object(detect, "new_account", lambda tool, name: {"tool": tool, "env": {"CODEX_HOME": f"~/{name}"}}):
            data = self.drive(DOWN, DOWN, ENTER, ENTER,              # add, Codex
                              BACK, inputs=["codex-2"], section="cuentas")
        self.assertEqual(data["work"]["general"]["normal"][-1], "codex-2/gpt-6-luna@medium", "a new account gets work")
        data = self.drive(ENTER, DOWN, ENTER, DOWN, DOWN, DOWN, ENTER,   # codex-1: up to 50%
                          DOWN, ENTER, BACK, BACK, inputs=["1"], section="cuentas")
        self.assertEqual((data["accounts"]["codex-1"]["use_up_to"], data["accounts"]["codex-1"]["max_parallel"]), (50, 1))
        data = self.drive(ENTER, UP, ENTER, BACK, inputs=["s"], section="cuentas")
        self.assertNotIn("codex-1", data["accounts"])
        self.assertFalse([r for r in data["work"]["general"]["normal"] if r.startswith("codex-1")])

    def test_manual_quota_forgives_typos(self):
        self.drive(*self.TOUR, inputs=["n"])
        data = self.drive(ENTER, DOWN, DOWN, DOWN, ENTER, DOWN, ENTER, BACK, BACK, section="cuentas",
                          inputs=["semana", "mucho", "40%", "pronto", "3h", "", "1.000.000", "n"])
        window = data["accounts"]["codex-1"]["windows"][0]
        self.assertEqual((window["used_pct"], window["limit_tokens"], data["accounts"]["codex-1"]["quota"]), (40, 1_000_000, "manual"))


class Hook(TeamTest):
    def test_blocks_secrets_and_keeps_other_hooks(self):
        hooks.install(self.repo)
        (self.repo / "k.py").write_text("k = 'ghp_" + "a" * 30 + "'\n")
        git.run(self.repo, "add", ".")
        done = subprocess.run(["git", "commit", "-m", "x"], cwd=self.repo, capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("token de GitHub", done.stderr)
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 0\n")
        self.assertIn("propio", hooks.install(self.repo))
        self.assertEqual(hook.read_text(), "#!/bin/sh\nexit 0\n")


class Profiles(TeamTest):
    def test_two_accounts_never_share_a_login(self):
        for tool in ("codex", "agy", "claude", "grok"):
            one, two = (detect.new_account(tool, f"{tool}-{n}")["env"] for n in (2, 3))
            self.assertNotEqual(one, two)
        env = detect.new_account("agy", "agy-2")["env"]
        self.assertEqual(env["HOME"], env["USERPROFILE"])
        self.assertEqual(env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1", "without it, Windows and desktop Linux share the keyring")
        for tool in ("opencode", "copilot"):
            with self.assertRaises(ValueError):
                detect.new_account(tool, f"{tool}-2")

    def flk_accounts(self, *args, login=0, status=0, mails=None) -> tuple[int, str]:
        """flk accounts, with a pretend sign-in. mails: {account folder: address that the CLI says}."""
        def says(account):
            folder = account.get("env", {}).get("HOME", "").rsplit("/", 1)[-1]
            return proc.Done(status, f"Signed in as {(mails or {}).get(folder, folder + '@example.com')} (Google OAuth).", False, 0.0)
        out = stdio.StringIO()
        with mock.patch.multiple(detect, login=lambda account: login, _status=says, tools=lambda: {}), \
                mock.patch.object(ui, "interactive", lambda: True), mock.patch.object(ui, "setup", lambda: None), \
                mock.patch.object(menu, "snapshot", lambda a: {n: {"account": n, "error": "", "windows": [], "models": []} for n in a}), \
                redirect_stdout(out), redirect_stderr(out):
            code = cli.main(["accounts", *args])
        self.assertNotIn("@", out.getvalue() + paths.user_config().read_text(encoding="utf-8"), "addresses are never shown or stored")
        return code, out.getvalue()

    def test_an_unfinished_login_adds_nothing(self):
        for result in ({"login": 1}, {"status": 1}):
            code, text = self.flk_accounts("add", "agy-2", "--tool", "agy", **result)
            self.assertEqual(code, 1)
            self.assertIn("No se ha añadido agy-2", text)
            self.assertNotIn("agy-2", config.load()["accounts"])
            self.assertFalse(detect.has_profile("agy-2"), "nothing is left behind")
        self.assertEqual(self.flk_accounts("add", "agy-2", "--tool", "agy")[0], 0)
        code, text = self.flk_accounts("login", "agy-2", login=1)
        self.assertEqual(code, 1)
        self.assertIn("No se completó", text)
        self.flk_accounts("add", "agy-2", "--tool", "agy", login=1)
        self.assertTrue(detect.has_profile("agy-2"), "a login that was there before is not thrown away")

    def test_the_same_login_twice_is_said_and_not_added(self):
        self.assertEqual(self.flk_accounts("add", "agy-2", "--tool", "agy")[0], 0)
        same = {"agy-2": "una@example.com", "agy-3": "una@example.com"}
        code, text = self.flk_accounts("add", "agy-3", "--tool", "agy", mails=same)
        self.assertEqual((code, "agy-3" in config.load()["accounts"]), (1, False))
        self.assertIn("Es la misma cuenta que agy-2", text)
        self.assertEqual(self.flk_accounts("add", "agy-3", "--tool", "agy")[0], 0)
        code, text = self.flk_accounts("login", "agy-3", mails=same)
        self.assertEqual(code, 1)
        self.assertIn("Es la misma cuenta que agy-2", text)
        self.assertEqual(self.flk_accounts("login", "agy-3"), (0, "agy-3: sesión iniciada.\n"))

    def test_prefer_warns_about_a_model_that_the_account_does_not_have(self):
        self.flk_accounts("add", "agy-2", "--tool", "agy")
        out, quota = stdio.StringIO(), Quota(config.load())
        quota.record_probe("agy-2", "", ["gemini-4-hydrogen-high"])
        quota.close()
        with mock.patch.object(ui, "setup", lambda: None), redirect_stdout(out):
            self.assertEqual(cli.main(["prefer", "general", "agy-2/gemini-4-neon-medium", "agy-2/gemini-4-hydrogen-high"]), 0)
        self.assertIn("agy-2 no tiene gemini-4-neon-medium", out.getvalue())
        self.assertEqual(out.getvalue().count("Aviso"), 1)

    def test_a_signed_in_profile_is_found_again(self):
        folder = paths.user_home() / "accounts" / "agy-2" / ".gemini" / "antigravity-cli"
        folder.mkdir(parents=True)
        with mock.patch.object(detect, "tools", lambda: {"agy": "x"}):
            self.assertEqual(set(detect.accounts()), {"agy"})
            (folder / "antigravity-oauth-token-unified").write_text("x")
            self.assertEqual(set(detect.accounts()), {"agy", "agy-2"})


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
        from tests.helpers import task

        def used(**spec):
            return [p.id for p in eng.packs if eng._uses(p, task("a", **spec))]
        self.assertEqual(used(scope=["a.py"]), [])
        self.assertEqual(used(scope=["a.py"], packs=["lean"]), ["lean"])
        self.assertEqual(used(scope=["a.html"], packs=["lean"]), ["frontend"])
        self.assertEqual(used(scope=["a.py"], packs=["lean", "debug"]), ["debug"])

    def test_switching_a_pack_off_says_when_the_project_keeps_it_on(self):
        (self.repo / "flock.toml").write_text('[packs]\nlean = "on"\n', encoding="utf-8")
        for args, still in (([], True), (["--project"], False)):
            with redirect_stdout(stdio.StringIO()) as out, mock.patch.object(cli, "_root", lambda: self.repo):
                cli.main(["pack", "disable", "lean", *args])
            self.assertEqual("--project" in out.getvalue(), still, out.getvalue())

    def test_a_part_that_cannot_be_checked_alone_is_checked_in_the_whole(self):
        from tests.helpers import plan, reply, task
        folder = paths.user_home() / "packs" / "demo"
        folder.mkdir(parents=True)
        (folder / "pack.json").write_text(json.dumps({
            "schema_version": 1, "id": "demo", "version": "1", "title": "Demo", "description": "d", "applies_to": ["*.demo"],
            "variants": {"x": {"title": "X", "gates": ["demo:run"]}}, "default_variant": "x",
            "gates": [{"id": "demo:run", "stage": "runtime", "command": ["{python}", "{pack}/p.py"]}]}))
        (folder / "p.py").write_text(
            "import pathlib\nfrom flock.common import gate\nserver = pathlib.Path('server.txt').exists()\n"
            "bad = 'malo' in pathlib.Path('a.demo').read_text()\n"
            "raise SystemExit(gate.emit(gate.result('demo:run', 'SKIPPED', skip_reason='no hay servidor') if not server else\n"
            "    gate.result('demo:run', 'FAIL' if bad else 'PASS', issues=[gate.issue('r', 'se ve mal')] if bad else [])))\n")
        config.update(paths.user_config(), {"packs": {"demo": "x"}})
        self.session.config = config.load(self.repo)
        self.agents(
            {"match": "Task: web \\(continued.*se ve mal", "write": {"a.demo": "bueno"}, "reply": reply()},
            {"match": "Task: web", "write": {"a.demo": "malo"}, "reply": reply()},
            {"match": "Task: api", "write": {"server.txt": "1"}, "reply": reply()})
        self.session.start("x", plan=plan(task("web", scope=["a.demo"], packs=["demo"]), task("api", scope=["server.txt"], after=["web"])))
        self.start_engine()
        self.question("merge")
        self.assertEqual(self.on_branch("a.demo"), "bueno")
        self.assertTrue(any("no hay servidor" in e for e in self.events("skipped")))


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
