"""Orders about accounts and the team with wrong input: said before anything is saved, with the order that repairs it."""
from __future__ import annotations

import tomllib

from flock.common import config, paths
from tests.test_newcomer_ordenes import OrdersCase


class Accounts(OrdersCase):
    def mine(self) -> dict:
        return config.read(paths.user_config())

    def test_a_name_that_cannot_be_used_or_is_taken(self):
        before = self.mine()
        for name in ("a b", "a/b", "a@b", "../x"):
            self.assertIn("no vale como nombre", self.flk("accounts", "add", "--tool", "mock", "--", name, code=1))
        self.assertIn("Ya hay una cuenta llamada uno", self.flk("accounts", "add", "uno", "--tool", "mock", code=1))
        for order in (["login", "nada"], ["remove", "nada"], ["enable", "nada"]):
            self.assertIn("No existe la cuenta 'nada'. Las que hay: flk accounts", self.flk("accounts", *order, code=1))
        self.assertEqual(self.mine(), before)

    def test_an_account_leaves_every_order_and_the_last_one_is_told(self):
        self.flk("prefer", "frontend", "dos/mock")
        self.flk("accounts", "remove", "dos")
        self.assertEqual(self.mine()["work"], {"general": {"normal": ["uno/mock"]}})
        self.assertIn("No queda ninguna cuenta activa", self.flk("accounts", "disable", "uno"))
        config.load(self.repo)

    def test_a_tool_that_does_not_exist_does_not_block_the_orders_that_repair_it(self):
        config.update(paths.user_config(), {"accounts": {"rara": {"tool": "nada"}}})
        self.assertIn("flk accounts remove rara", self.flk("accounts"))
        self.assertIn("flk accounts remove rara", self.flk("doctor", code=1))
        self.flk("accounts", "remove", "rara")
        self.assertNotIn("rara", self.mine()["accounts"])

    def test_quota_with_wrong_values(self):
        before = self.mine()
        for args, said in ((["set"], "Falta la cuenta"), (["set", "uno"], "Falta decir cuánto"), (["set", "nada", "--used", "3"], "No existe la cuenta"),
                           (["set", "uno", "--used", "3", "--pool", "x"], "no tiene el grupo"), (["set", "uno", "--resets", "900d"], "un año"),
                           (["show", "uno", "--used", "4"], "flk quota set"), (["show", "nada"], "No existe la cuenta")):
            self.assertIn(said, self.flk("quota", *args, code=1))
        self.assertEqual(self.mine(), before)

    def test_prefer_does_not_pretend(self):
        self.assertIn("Primero di quién", self.flk("prefer", "frontend", "--only", code=1))
        self.assertIn("Elige una", self.flk("prefer", "frontend", "uno/mock", "--clear", code=1))
        self.flk("prefer", "frontend", "uno/mock", "--advanced")
        self.assertIn("flk prefer frontend --clear --advanced", self.flk("prefer", "frontend", "--clear", code=1))
        (self.repo / "flock.toml").write_text('[work.frontend]\nnormal = ["dos/mock"]\n')
        self.assertIn("cuenta más lo que dice su flock.toml", self.flk("prefer", "frontend", "uno/mock"))

    def test_options_that_would_be_ignored(self):
        self.assertIn("solo valen con --yes", self.flk("config", "--level", "L2", code=1))
        self.assertIn("al menos un nombre", self.flk("config", "--yes", "--accounts", ",", code=1))
        self.assertIn("No existe el pack 'nada'", self.flk("config", "--yes", "--pack", "nada", code=1))
        self.assertIn("No existe el pack 'nada'", self.flk("pack", "disable", "nada", code=1))
        self.assertIn("No conozco 'vim'", self.flk("skill", "vim", code=1))
        self.assertIn("--port debe ser", self.flk("dashboard", "--port", "70000", code=1))
        self.assertNotIn("packs", tomllib.loads(paths.user_config().read_text(encoding="utf-8")))
