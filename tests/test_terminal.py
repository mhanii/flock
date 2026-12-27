"""flk config in a real terminal: real processes, real key codes, and stand-ins for the vendors' CLIs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import select
import shutil
import sys
import tempfile
import time
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
UP, DOWN, ENTER, ESC, SPACE = "\x1b[A", "\x1b[B", "\r", "\x1b", " "

CODEX = '''#!{python}
import json, sys
if sys.argv[1] == "login":
    import os, pathlib
    pathlib.Path(os.environ["CODEX_HOME"], "auth.json").write_text("{{}}")
    print("signed in")
elif sys.argv[1] == "app-server":
    for line in sys.stdin:
        m = json.loads(line)
        if m.get("method") == "account/rateLimits/read":
            r = {{"rateLimits": {{"primary": {{"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 4102444800}}}}}}
        elif m.get("method") == "model/list":
            r = {{"data": [{{"id": "gpt-6.2-sol"}}, {{"id": "gpt-6-luna"}}]}}
        else:
            r = {{}}
        if "id" in m:
            print(json.dumps({{"id": m["id"], "result": r}}), flush=True)
'''
AGY = '''#!{python}
import json, os, pathlib, sys
token = pathlib.Path(os.environ["HOME"], ".gemini/antigravity-cli/antigravity-oauth-token")
extra = os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE") == "1"
if sys.argv[1] == "login" and "--status" in sys.argv:
    print("Signed in as", token.read_text() if extra else "uno@example.com")
elif sys.argv[1] == "login":
    assert extra, "an extra account must not touch the main login"
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(pathlib.Path(os.environ["PATH"].split(":")[0], "next-login").read_text())
elif extra and not token.exists():
    sys.exit("not signed in")
elif sys.argv[1] == "usage":
    buckets = [{{"window": "5h", "remaining_fraction": 0.9, "reset_time": "2099-01-01T00:00:00Z"}}]
    print(json.dumps({{"command": {{"data": {{"groups": [{{"name": "Gemini Models", "buckets": buckets}}]}}}}}}))
else:
    print("gemini-4-neon-medium", "Neon", sep=chr(9))
    print("gemini-4-neon-high", "Neon alto", sep=chr(9))
'''


@unittest.skipIf(os.name == "nt", "needs a pseudo-terminal")
class Terminal(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        (self.home / ".codex").mkdir()
        (self.home / ".codex" / "auth.json").write_text("{}")
        (self.home / "bin").mkdir()
        for name, text in (("codex", CODEX), ("agy", AGY)):
            file = self.home / "bin" / name
            file.write_text(text.format(python=sys.executable))
            file.chmod(0o755)
        (self.home / "bin" / "git").symlink_to(shutil.which("git"))

    def open(self, *args):
        import fcntl
        import pty
        import struct
        import termios
        pid, self.fd = pty.fork()
        if pid == 0:
            os.chdir(self.home)
            env = {"HOME": str(self.home), "PATH": str(self.home / "bin"), "TERM": "xterm-256color", "LANG": "C.UTF-8"}
            os.execve(sys.executable, [sys.executable, str(ROOT / "flk.py"), *args], env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        self.pid, self.seen = pid, ""

    def expect(self, text, timeout=30):
        """Read until `text` is on screen after the last key."""
        deadline = time.time() + timeout
        while text not in self.seen:
            if time.time() > deadline:
                self.fail(f"'{text}' did not appear. Screen:\n{self.seen[-1500:]}")
            if select.select([self.fd], [], [], 0.2)[0]:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    self.fail(f"The program ended before '{text}':\n{self.seen[-1500:]}")
                self.seen += re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", data.decode(errors="replace"))

    def press(self, *keys):
        self.seen = ""
        for key in keys:
            os.write(self.fd, key.encode())
            time.sleep(0.15)  # As a person types. A lone Esc must not swallow the next key.

    def close(self):
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                if select.select([self.fd], [], [], 0.2)[0] and not os.read(self.fd, 65536):
                    break
            except OSError:
                break
        code = os.waitstatus_to_exitcode(os.waitpid(self.pid, 0)[1])
        os.close(self.fd)
        return code

    def config(self):
        return tomllib.loads((self.home / ".flock" / "config.toml").read_text(encoding="utf-8"))

    def test_first_time_then_change_one_thing(self):
        self.open("config")
        self.expect("¿Cuáles puede usar Flock?")
        self.expect("usado 5h 25%")
        self.press(ENTER)
        self.expect("¿Añadir otra cuenta?")
        self.press("n\r")
        self.expect("¿quién va primero?")
        self.press(SPACE, SPACE, ENTER)                 # the first account goes last
        self.expect("Ahora mismo lo haría")
        self.press(ENTER)
        self.expect("alguien concreto")
        self.press(SPACE, ENTER)                        # Frontend
        self.expect("¿para cuál?")
        self.press(DOWN, ENTER)
        self.expect("trabajo avanzado: ¿quién va primero?")
        self.press(SPACE, ENTER)
        self.expect("¿Guardar?")
        self.press(ENTER)
        self.expect("¿Cuánto quieres intervenir?")
        self.press(ENTER)
        self.expect("4 de 4")
        self.expect("No usar") if (ROOT / "packs").is_dir() else None
        self.press(UP, ENTER) if (ROOT / "packs").is_dir() else None
        self.expect("Listo.")
        self.assertEqual(self.close(), 0)
        data = self.config()
        general = data["work"]["general"]["normal"]
        self.assertEqual(sorted(general), ["agy/gemini-4-neon-medium", "codex/gpt-6.2-sol@medium"])
        self.assertEqual(len(data["work"]["frontend"]["advanced"]), 1)

        self.open("config", "cuentas")                  # a second Codex subscription
        self.expect("Añadir una cuenta")
        self.press(DOWN, DOWN, ENTER)
        self.expect("¿De qué herramienta?")
        self.expect("sin instalar")
        self.press(DOWN, ENTER)
        self.expect("Ponle un nombre corto [codex-2]")
        self.press(ENTER)
        self.expect("codex-2 añadida")
        self.press(ESC)
        self.assertEqual(self.close(), 0)
        after = self.config()
        self.assertEqual(after["work"]["general"]["normal"], [*general, "codex-2/gpt-6.2-sol@medium"])
        self.assertTrue((self.home / ".flock" / "accounts" / "codex-2" / "auth.json").is_file())

    def test_a_second_antigravity_account(self):
        self.open("config", "--yes", "--accounts", "agy")
        self.assertEqual(self.close(), 0)
        for login, answer in (("Uno@example.com", "Es la misma cuenta que agy"), ("dos@example.com", "agy-2 añadida")):
            (self.home / "bin" / "next-login").write_text(login)
            self.open("config", "cuentas")
            self.expect("Añadir una cuenta")
            self.press(UP, UP, ENTER)
            self.expect("¿De qué herramienta?")
            self.press(ENTER)
            self.expect("Ponle un nombre corto [agy-2]")
            self.press(ENTER)
            self.expect(answer)
            self.press(ESC)
            self.assertEqual(self.close(), 0)
            if "misma" in answer:
                self.assertFalse((self.home / ".flock" / "accounts" / "agy-2").exists(), "a rejected login is not kept")
        data = self.config()
        self.assertEqual(data["accounts"]["agy-2"]["env"]["HOME"], "~/.flock/accounts/agy-2")
        self.assertNotIn("env", data["accounts"]["agy"], "the first account keeps using the normal login")
        self.assertEqual(data["work"]["general"]["normal"], ["agy/gemini-4-neon-medium", "agy-2/gemini-4-neon-medium"])
        self.assertNotIn("example.com", json.dumps(data) + self.seen, "addresses are never stored or shown")

    def test_ctrl_c_leaves_the_terminal_usable(self):
        self.open("config")
        self.expect("¿Cuáles puede usar Flock?")
        self.press("\x03")
        self.assertEqual(self.close(), 130)

    def test_ctrl_d_at_a_question_leaves_like_ctrl_c(self):
        (self.home / ".flock").mkdir()
        (self.home / ".flock" / "config.toml").write_text('[accounts.uno]\ntool = "mock"\n')
        self.open("run")
        self.expect("¿Qué quieres construir?")
        self.press("\x04")
        self.assertEqual(self.close(), 130, "an error of Python ends with 1")


if __name__ == "__main__":
    unittest.main()
