"""Saving the settings keeps what a person wrote in the file: comments, order and format."""
from __future__ import annotations

import contextlib
import copy
import io
import os
from pathlib import Path
import random
import re
import shutil
import tempfile
import tomllib
import unittest
from unittest import mock

from flock import cli
from flock.common import config, git, paths
from flock.common.toml_edit import edit, same

MINE = '''\
# Mi configuración

permissions = "auto"        # nunca bypass

# La cuenta del trabajo
[accounts.uno]
tool = 'mock'               # simulada
env = { A = "x" }
# use_up_to = 70

[accounts.dos]
tool = "mock"

  [[accounts.dos.windows]]  # la de cinco horas
  name = "5h"
  used_pct = 10

  # la semanal
  [[accounts.dos.windows]]
  name = "week"

[work.general]
normal = [
    "uno/mock",             # el barato
    # de reserva
    "dos/mock"
]

# Lo último
[limits]
max_parallel = 2
'''


def _set(*path, to):
    def change(data):
        for part in path[:-1]:
            data = data[part] if isinstance(part, int) else data.setdefault(part, {})
        data[path[-1]] = to
    return change


def _drop(*path):
    def change(data):
        for part in path[:-1]:
            data = data[part]
        del data[path[-1]]
    return change


# Name, text, change and the text that must come out.
CASES = [
    ("valor", 'a = 1  # uno\nb = 2\n', _set("a", to=5), 'a = 5  # uno\nb = 2\n'),
    ("de entero a lógico", 'a = 1\n', _set("a", to=True), 'a = true\n'),
    ("nada", 'b=1\na   =  0x10 # x\n', lambda d: None, 'b=1\na   =  0x10 # x\n'),
    ("almohadilla en un texto", 'a = "x # no" # sí\n', _set("a", to="#"), 'a = "#" # sí\n'),
    ("claves entre comillas", '["a.b"."c]"]\n"x = y" = 1 # z\n', _set("a.b", "c]", "x = y", to=2), '["a.b"."c]"]\n"x = y" = 2 # z\n'),
    ("texto de varias líneas", 'a = """\n[no]\n# no\nb = 1 \\""""" # c\nb = 1\n', _set("b", to=2), 'a = """\n[no]\n# no\nb = 1 \\""""" # c\nb = 2\n'),
    ("literal de varias líneas", "a = '''\n[t]\n# '''\n[t]\nb = 1\n", _set("t", "b", to=2), "a = '''\n[t]\n# '''\n[t]\nb = 2\n"),
    ("quitar texto de varias líneas", 'a = """\nx\n""" # c\n# d\nb = 1\n', _drop("a"), '# d\nb = 1\n'),
    ("CRLF", '# c\r\na = 1 # x\r\n\r\n[t]\r\nb = 1\r\n', lambda d: (_set("a", to=2)(d), _set("t", "c", to=3)(d), _set("u", "d", to=4)(d)),
     '# c\r\na = 2 # x\r\n\r\n[t]\r\nb = 1\r\nc = 3\r\n\r\n[u]\r\nd = 4\r\n'),
    ("sin final de línea", '[t]\na = 1', _set("t", "b", to=2), '[t]\na = 1\nb = 2\n'),
    ("sin final de línea, tabla", '[t]\na = 1 # c', _set("u", "b", to=2), '[t]\na = 1 # c\n\n[u]\nb = 2\n'),
    ("puntos", 'q.a = 1 # x\nz = 1\n', _set("q", "b", to=2), 'q.a = 1 # x\nq.b = 2\nz = 1\n'),
    ("puntos, tabla", '[t]\nq.a = 1\n', _set("t", "q", "b", to={"c": 2}), '[t]\nq.a = 1\nq.b = { c = 2 }\n'),
    ("puntos, quitar todo", '[t]\nq.a = 1\nq.b = 2\nz = 1\n', _drop("t", "q"), '[t]\nz = 1\n'),
    ("tabla en línea", '[t]\nenv = { A = "x", B = "y" } # c\n', _set("t", "env", "A", to="z"), '[t]\nenv = { A = "z", B = "y" } # c\n'),
    ("tabla en línea, quitar", 't = { a = 1, b = 2 } # c\n', _drop("t", "a"), 't = { b = 2 } # c\n'),
    ("lista de tablas en línea", 'w = [{n = 1}, {n = 2}] # c\n', _drop("w", 0), 'w = [{ n = 2 }] # c\n'),
    ("lista", 'a = [\n  "x", # equis\n  # nota\n  "y"\n] # c\n', _set("a", to=["y", "z", "x"]), 'a = [\n  # nota\n  "y",\n  "z",\n  "x", # equis\n] # c\n'),
    ("lista, quitar", 'a = [ # todas\n  "x", # equis\n  # nota\n  "y", # i\n]\n', _set("a", to=["x"]), 'a = [ # todas\n  "x", # equis\n  # nota\n]\n'),
    ("lista mal repartida", 'a = ["x", # equis\n  "y"] # c\n', _set("a", to=["y"]), '# equis\na = ["y"] # c\n'),
    ("primera clave", '# Mío\n\n# De t\n[t]\na = 1\n', _set("p", to=1), '# Mío\n\np = 1\n\n# De t\n[t]\na = 1\n'),
    ("primera clave en un archivo de Flock", f'# {config.HEADER}\n[t]\na = 1\n', _set("p", to=1), f'# {config.HEADER}\np = 1\n\n[t]\na = 1\n'),
    ("solo comentarios", '# Mío\n', _set("t", "a", to=1), '# Mío\n\n[t]\na = 1\n'),
    ("tabla junto a sus hermanas", '[a.x]\nk = 1\n# j = 2\n\n# De b\n[b]\nk = 1\n', _set("a", "y", to={"k": 2}),
     '[a.x]\nk = 1\n# j = 2\n\n[a.y]\nk = 2\n\n# De b\n[b]\nk = 1\n'),
    ("tabla que solo existía por otra", '[a.x]\nk = 1\n\n[b]\n', _set("a", "j", to=2), '[a.x]\nk = 1\n\n[a]\nj = 2\n\n[b]\n'),
    ("quitar tabla", '[a]\nk = 1\n\n# De x\n[a.x]\nk = 1\n\n[b]\nk = 1\n', _drop("a", "x"), '[a]\nk = 1\n\n# De x\n\n[b]\nk = 1\n'),
    ("quitar la última y dejarla vacía", '[w.g]\nk = 1 # c\n', _drop("w", "g"), '[w]\n'),
    ("lista de tablas, quitar la primera", '# 1\n[[w]]\nn = 1\n[w.s]\nx = 1\n\n# 2\n[[w]] # dos\nn = 2\n', _drop("w", 0), '# 1\n\n# 2\n[[w]] # dos\nn = 2\n'),
    ("lista de tablas, añadir", '[[a.w]]\nn = 1 # c\n\n[z]\n', lambda d: d["a"]["w"].append({"n": 2}), '[[a.w]]\nn = 1 # c\n\n[[a.w]]\nn = 2\n\n[z]\n'),
    ("lista de tablas, vacía", '[a]\nk = 1\n[[a.w]]\nn = 1\n', _set("a", "w", to=[]), '[a]\nk = 1\nw = []\n'),
    ("tabla dentro de una lista", '[[w]]\nn = 1\n[[w]]\nn = 2\n[w.s.t]\nx = 1 # c\n', _set("w", 1, "s", "t", "x", to=2), '[[w]]\nn = 1\n[[w]]\nn = 2\n[w.s.t]\nx = 2 # c\n'),
    ("tabla que pasa a valor", 'k = 1\n[t]\na = 1\n', _set("t", to=False), 'k = 1\nt = false\n'),
    ("fechas", 'd = 2026-01-02 03:04:05Z # c\na = 1\n', _set("a", to=2), 'd = 2026-01-02 03:04:05Z # c\na = 2\n'),
]


class EditTest(unittest.TestCase):
    def test_hard_cases(self):
        for name, text, change, expected in CASES:
            with self.subTest(name):
                data = tomllib.loads(text)
                change(data)
                self.assertEqual(edit(text, data), expected)
                self.assertTrue(same(tomllib.loads(expected), data))
                self.assertEqual(edit(expected, data), expected)

    def test_add_and_remove_does_not_make_the_file_grow(self):
        for path, value in ((("profile",), "x"), (("accounts", "tres"), {"tool": "mock", "windows": [{"name": "5h"}]}), (("work", "docs"), {"normal": ["uno"]}),
                            (("limits", "max_tasks"), 3), (("packs",), {"a": "b"})):
            for text in (MINE, MINE.replace("\n\n", "\n"), MINE.replace("\n", "\r\n"), MINE.rstrip()):
                with self.subTest(path, text=text[:40]):
                    seen = []
                    for _ in range(4):
                        data = tomllib.loads(text)
                        _set(*path, to=copy.deepcopy(value))(data)
                        text = edit(text, data)
                        _drop(*path)(data)
                        text = edit(text, data)
                        seen.append(text)
                    self.assertEqual(seen[1:], seen[:1] * 3)

    def test_any_change_to_any_file(self):
        rnd = random.Random(7)
        for n in range(700):
            text = _document(rnd)
            data = tomllib.loads(text)
            for _ in range(rnd.randint(1, 4)):
                _mutate(rnd, data)
            with self.subTest(n, text=text, data=data):
                new = edit(text, data)
                self.assertIsNotNone(new)
                self.assertTrue(same(tomllib.loads(new), data))
                self.assertEqual(edit(new, data), new)
                for note in re.findall(r"^[ \t]*(# n[1-9]\d*)", text, re.M):  # n0 goes with its value.
                    self.assertRegex(new, rf"(?m)^[ \t]*{note}\b")


KEYS = ["a", "b", "c", "d-1", "e f", "g.h", "ñ", "env"]
VALUES = [0, 1, True, 1.0, -2.5, "", "x", 'co"mi\\llas', "# no", "[t]", "a = 1\nb", "é\x7f\t", [], ["x", "y"], [1, [2, "]"]], [{"k": 1}, {"k": 2}], {}, {"k": "}"}]
WRITTEN = ["1", "0x1F", "1_000", "1e3", "inf", "true", '"x"', "'li\\t'", '"""\n# no\n[no]\n\\"""x"""""', "'''\na = 1 # '''", "2026-01-02 03:04:05Z", "07:32:00",
           "[]", '["x", "y"]', '[\n  "x", # n0\n  # n0\n  "y"\n  ]', '[ "x",\n\n # n0\n "#", ]', "{}", "{ k = 1, 'l' = [1, 2], m.n = '}' }", '[{k = 1}, {k = "]"}]']


def _document(rnd) -> str:
    """Written as a person would, with every form of the language."""
    count, parts, tables = iter(range(1, 999)), [], []

    def name(key):
        return key if re.fullmatch(r"[\w-]+", key, re.A) and rnd.random() < 0.8 else f'"{key}"' if rnd.random() < 0.5 else f"'{key}'"

    def pairs(indent):
        out = ""
        for key in rnd.sample(KEYS, rnd.randint(0, 4)):
            out += "\n" * (rnd.random() < 0.2)
            if rnd.random() < 0.3:
                out += f"{indent}# n{next(count)}\n"
            dots = "".join(rnd.choice([".", " . "]) + name(k) for k in rnd.sample(KEYS, rnd.choice([0, 0, 0, 1, 2])))
            out += f"{indent}{name(key)}{dots}{rnd.choice(['=', ' = ', '   =  '])}{rnd.choice(WRITTEN)}{rnd.choice(['', '', ' # fin', '  '])}\n"
        return out

    parts.append(pairs(""))
    for _ in range(rnd.randint(0, 6)):
        path = [rnd.choice(tables)] if tables and rnd.random() < 0.5 else []
        path = ".".join([*path, *(name(k) for k in rnd.sample(KEYS, rnd.randint(1, 2)))])
        tables.append(path)
        note = f"# n{next(count)}\n" if rnd.random() < 0.4 else ""
        head = f"[[{path}]]" if rnd.random() < 0.3 else f"[ {path} ]" if rnd.random() < 0.2 else f"[{path}]"
        parts.append("\n" * rnd.randint(0, 2) + note + head + rnd.choice(["", " # cab"]) + "\n" + pairs(rnd.choice(["", "  "])))
    text = ""
    for part in parts:  # A part that does not go with the ones before it is left out.
        try:
            tomllib.loads(text + part)
        except tomllib.TOMLDecodeError:
            continue
        text += part
    text += rnd.choice(["", "\n", f"# n{next(count)}\n", f"\n# n{next(count)}"])
    text = text.rstrip("\n") if rnd.random() < 0.2 else text
    return text.replace("\n", "\r\n") if rnd.random() < 0.3 else text


def _mutate(rnd, data) -> None:
    while (inner := [v for v in (data.values() if isinstance(data, dict) else data) if isinstance(v, (dict, list)) and v]) and rnd.random() < 0.7:
        data = rnd.choice(inner)
    value = copy.deepcopy(rnd.choice(VALUES))
    if isinstance(data, list):
        what = rnd.random()
        if what < 0.4:
            data.pop(rnd.randrange(len(data)))
        elif what < 0.7:
            data.insert(rnd.randint(0, len(data)), value)
        else:
            rnd.shuffle(data)
    elif data and rnd.random() < 0.4:
        del data[rnd.choice(list(data))]
    else:
        data[rnd.choice(KEYS)] = value


class OrdersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"FLOCK_HOME": str(self.tmp / "home"), "HOME": str(self.tmp)})
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git.run(self.repo, "init", "-q", "-b", "main")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.file = paths.user_config()
        self.file.parent.mkdir()
        self.file.write_bytes(MINE.encode())

    def flk(self, *argv) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(cli.main(list(argv)), 0, out.getvalue())
        return out.getvalue()

    def test_every_order_keeps_what_the_person_wrote(self):
        for argv, old, new in (
                (("accounts", "disable", "uno"), 'env = { A = "x" }\n', 'env = { A = "x" }\nenabled = false\n'),
                (("prefer", "general", "dos/mock", "uno/mock"),
                 '    "uno/mock",             # el barato\n    # de reserva\n    "dos/mock"\n', '    # de reserva\n    "dos/mock",\n    "uno/mock",             # el barato\n'),
                (("prefer", "docs", "uno/mock"), '"dos/mock"\n]\n', '"dos/mock"\n]\n\n[work.docs]\nnormal = ["uno/mock"]\n'),
                (("profile", "software"), 'bypass\n', 'bypass\nprofile = "software"\n')):
            with self.subTest(argv):
                self.file.write_bytes(MINE.encode())
                for _ in range(2):
                    self.flk(*argv)
                    self.assertEqual(self.file.read_text(encoding="utf-8"), MINE.replace(old, new))

    def test_quota_set_keeps_each_window_with_its_comments(self):
        for _ in range(2):
            self.flk("quota", "set", "dos", "--window", "5h", "--used", "55")
            text = re.sub(r"  set_at = .*\n", "", self.file.read_text(encoding="utf-8"))
            self.assertEqual(text, MINE.replace("used_pct = 10\n", "used_pct = 55.0\n" + '  pool = "default"\n').replace(
                '[accounts.dos]\ntool = "mock"\n', '[accounts.dos]\ntool = "mock"\nquota = "hybrid"\n'))

    def test_config_yes_keeps_the_comments(self):
        self.flk("config", "--yes")
        text = self.file.read_text(encoding="utf-8")
        for note in re.findall(r"#.*", MINE):
            self.assertIn(note, text)
        self.flk("config", "--yes")
        self.assertEqual(self.file.read_text(encoding="utf-8"), text)

    def test_a_project_file_with_bom_and_windows_lines(self):
        file = self.repo / "flock.toml"
        before = '\ufeff# Del equipo\r\n[verify]\r\ncommands = [["true"]] # rápido\r\n'
        file.write_bytes(before.encode())
        for _ in range(2):
            self.flk("pack", "enable", "lean", "--project")
        variant = config.read(file)["packs"]["lean"]
        self.assertEqual(file.read_bytes().decode(), before + f'\r\n[packs]\r\nlean = "{variant}"\r\n')

    def test_a_new_file_has_the_header_and_an_old_one_only_what_it_had(self):
        self.file.unlink()
        config.save(self.file, {"a": 1}, config.HEADER)
        self.assertEqual(self.file.read_text(encoding="utf-8"), f"# {config.HEADER}\na = 1\n")
        self.file.write_text("a = 1\n", encoding="utf-8")
        config.save(self.file, {"a": 2}, config.HEADER)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "a = 2\n")

    def test_if_it_cannot_keep_them_it_leaves_a_copy_and_says_so(self):
        said = io.StringIO()
        with mock.patch.object(config, "edit", return_value=None), contextlib.redirect_stderr(said):
            config.save(self.file, {"a": 1})
            config.save(self.file, {"a": 2})
        self.assertEqual(self.file.read_text(encoding="utf-8"), "a = 2\n")
        self.assertEqual(self.file.with_name("config.toml.bak").read_text(encoding="utf-8"), MINE)
        self.assertEqual(self.file.with_name("config.toml.bak1").read_text(encoding="utf-8"), "a = 1\n")
        self.assertIn("config.toml.bak", said.getvalue())


if __name__ == "__main__":
    unittest.main()
