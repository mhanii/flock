"""The settings files written by hand: what is wrong is said with its file, and nothing valid is refused."""
from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib
import unittest
from unittest import mock

from flock import cli
from flock.common import config, paths
from tests.helpers import TeamTest

DOCS = Path(__file__).resolve().parents[1] / "docs"
MOCK = '[accounts.uno]\ntool = "mock"\n'


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        old = os.environ.get("FLOCK_HOME")
        os.environ["FLOCK_HOME"] = str(self.tmp / "home")
        self.addCleanup(lambda: os.environ.pop("FLOCK_HOME") if old is None else os.environ.update(FLOCK_HOME=old))
        self.mine, self.project = paths.user_config(), self.tmp / "p" / "flock.toml"
        self.mine.parent.mkdir()
        self.project.parent.mkdir()

    def refused(self, mine: str | bytes = "", project: str = "") -> str:
        self.mine.write_bytes(mine.encode() if isinstance(mine, str) else mine)
        self.project.write_text(project, encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            config.load(self.project.parent)
        return str(caught.exception)

    def test_a_file_that_cannot_be_read_says_where_and_what_to_write(self):
        for text, line, advice in (("permissions = auto\n", 1, "entre comillas"), ("[limits]\nmax_tasks = 3\n[limits]\n", 3, "júntalos"),
                                   ('[a]\nb = "C:\\Users\\ana"\n', 2, "comillas simples")):
            said = self.refused(text)
            self.assertIn(f"línea {line}, ", said)
            self.assertIn(advice, said)
        said = self.refused("\n# contraseña\n".encode("latin-1"))
        self.assertIn(f"{self.mine} no es texto UTF-8 (línea 2)", said)
        self.mine.unlink()
        self.mine.mkdir()
        with self.assertRaisesRegex(ValueError, "es una carpeta"):
            config.load()

    def test_a_home_that_is_a_file(self):
        (self.tmp / "archivo").touch()
        os.environ["FLOCK_HOME"] = str(self.tmp / "archivo" / "dentro")
        with self.assertRaisesRegex(ValueError, "archivo es un archivo, y debe ser una carpeta"):
            config.load()

    def test_what_is_wrong_comes_with_its_file(self):
        self.assertIn(f"en {self.mine}:\n- limits.max_tasks", self.refused("[limits]\nmax_tasks = 0\n"))
        self.assertIn(f"en {self.project}:\n- limits.max_tasks", self.refused(MOCK, "[limits]\nmax_tasks = 0\n"))
        said = self.refused("[critic]\nrounds = 99\n", "[limits]\nmax_tasks = 0\n")
        self.assertIn(f"en {self.mine}:\n- critic.rounds", said)
        self.assertIn(f"en {self.project}:\n- limits.max_tasks", said)
        self.assertIn(str(self.project), self.refused("", 'profile = "nada"\n'))

    def test_values_that_break_a_job_later_are_refused(self):
        for text, name in (("[limits]\nmax_parallel = 0\n", "limits.max_parallel"), ("[limits]\ntask_timeout_m = inf\n", "limits.task_timeout_m"),
                           ("[limits]\nmax_parallel = nan\n", "limits.max_parallel"), ('[context]\nlog_lines = "60"\n', "context.log_lines"),
                           ('[context]\nrepo_map_chars = "mucho"\n', "context.repo_map_chars"), ('[verify]\ntimeout_s = "5m"\n', "verify.timeout_s"),
                           ('[github]\nenabled = "false"\n', "github.enabled"), ('[pricing]\nm = "x"\n', "pricing.m"), ("roles = [1]\n", "roles"),
                           ('[packs]\nfrontend = 3\n', "packs.frontend"), ('[work.general]\nonly = "no"\n', "work.general.only"),
                           (MOCK + 'enabled = "false"\n', "accounts.uno.enabled"), (MOCK + 'env = "X=1"\n', "accounts.uno.env"),
                           (MOCK + 'use_up_to = "70"\n', "accounts.uno.use_up_to"), (MOCK + 'max_parallel = "2"\n', "accounts.uno.max_parallel"),
                           (MOCK + 'windows = "semana"\n', "accounts.uno.windows"), (MOCK + "command = 3\n", "accounts.uno.command"),
                           ('accounts = "codex"\n', "accounts"), ('[accounts."mi cuenta"]\ntool = "mock"\n[work.general]\nnormal = []\n', "accounts.mi cuenta")):
            with self.subTest(text):
                self.assertIn(f"\n- {name}", self.refused(text))

    def test_what_already_worked_is_still_accepted(self):
        for text in ("[quota]\nrefresh_s = 0\nreserve_pct = 0\nwarn_pct = 101\n", "[limits]\nmax_run_m = 0\nmax_budget_usd = 0\nmax_echo = 0\ntask_timeout_m = 0.5\n",
                     "[context]\nlog_lines = 0\nrepo_map_chars = 0\n", "[packs]\nfrontend = true\nlean = false\n", MOCK + "max_parallel = 0\nuse_up_to = 62.5\n",
                     '[accounts."mi cuenta"]\ntool = "mock"\n', '[accounts."ana@correo.es"]\ntool = "mock"\n',
                     MOCK + "env = { N = 1, B = true }\n", MOCK + "[[accounts.uno.windows]]\nname = \"semana\"\nresets_at = 2026-12-30T10:00:00Z\n"):
            with self.subTest(text):
                self.mine.write_text(text, encoding="utf-8")
                config.load()
                self.assertEqual(config.notices(), [])

    def test_the_examples_of_the_docs_are_valid_and_have_no_notices(self):
        seen = 0
        for page in ("configurar.md", "referencia.md"):
            for body in re.findall(r"^```toml\n(.*?)^```", (DOCS / page).read_text(encoding="utf-8"), re.M | re.S):
                if "instructions" in tomllib.loads(body):
                    continue  # Their files are not here.
                with self.subTest(body):
                    self.mine.write_text(body, encoding="utf-8")
                    config.load()
                    self.assertEqual(config.notices(), [])
                seen += 1
        self.assertGreater(seen, 4)

    def test_a_setting_that_does_nothing_is_told(self):
        self.mine.write_text('[limit]\na = 1\n[limits]\nmax_paralel = 2\nlevel = "L1"\npermissions = "auto"\n' + MOCK + "use_upto = 3\n", encoding="utf-8")
        self.project.write_text('permissions = "bypass"\n' + MOCK, encoding="utf-8")
        said = "\n".join(config.notices(self.project.parent))
        for text in ("[limit] no existe. ¿Querías decir limits?", "max_paralel no existe. ¿Querías decir max_parallel?", "limits.level no existe aquí: va en [autonomy]",
                     "va al principio del archivo", "use_upto no existe. ¿Querías decir use_up_to?", f"{self.project}: accounts solo cuenta", f'{self.project}: permissions = "bypass"'):
            self.assertIn(text, said)
        config.load(self.project.parent)


class InUseTest(TeamTest):
    def test_doctor_and_config_show_what_does_nothing(self):
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        (self.repo / "flock.toml").write_text("[limits]\nmax_paralel = 1\n", encoding="utf-8")
        for argv in (["doctor"], ["config"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), mock.patch("sys.stdin", io.StringIO()):
                self.assertEqual(cli.main(argv), 0, out.getvalue())
            self.assertIn("¿Querías decir max_parallel?", out.getvalue())

    def test_a_job_says_once_that_the_new_settings_are_wrong(self):
        engine, file = self.idle_engine(), self.repo / "flock.toml"
        file.write_text('[limits]\nmax_parallel = "tres"\n', encoding="utf-8")
        for _ in range(4):
            engine._reload()
        told = [e["text"] for e in self.store.all("SELECT * FROM events") if "configuración anterior" in e["text"]]
        self.assertEqual(len(told), 1, told)
        self.assertIn(str(file), told[0])
        file.write_text("[limits]\nmax_parallel = 7\n", encoding="utf-8")
        engine._reload()
        self.assertEqual((engine.config["limits"]["max_parallel"], engine.watch.problem), (7, ""))


if __name__ == "__main__":
    unittest.main()
