"""A temporary repo and a team of fake agents. Real processes, real git, zero tokens."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest

from flock.budget.quota import Quota
from flock.common import config, git, paths
from flock.control import engine, mail
from flock.control.session import Session


def reply(status="done", summary="hecho", messages=(), question=None, preview=None) -> dict:
    return {"status": status, "summary": summary, "question": question, "messages": list(messages), "preview": preview}


def task(key, *, scope=(), after=(), verify=(), what="", role=None, packs=(), kind="general", difficulty="normal") -> dict:
    return {"key": key, "title": f"Tarea {key}", "what": what or f"Do {key}", "acceptance": [], "scope": list(scope),
            "kind": kind, "difficulty": difficulty, "depends_on": list(after), "verify": [list(v) for v in verify], "role": role, "packs": list(packs), "preview": None}


def plan(*tasks) -> dict:
    return {"summary": "Plan de prueba", "interfaces": [], "tasks": list(tasks), "questions": []}


class TeamTest(unittest.TestCase):
    """Each test gets its own FLOCK_HOME, repo and script of agent behaviour."""

    accounts = {"uno": {"tool": "mock"}, "dos": {"tool": "mock"}}
    settings: dict = {}

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flock-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        old = os.environ.get("FLOCK_HOME")
        os.environ["FLOCK_HOME"] = str(self.tmp / "home")
        self.addCleanup(lambda: os.environ.pop("FLOCK_HOME") if old is None else os.environ.update(FLOCK_HOME=old))
        self.script = self.tmp / "script.json"
        accounts = {k: {**a, "env": {"FLOCK_MOCK_SCRIPT": str(self.script)}} for k, a in self.accounts.items()}
        config.save(paths.user_config(), config.merge(
            {"accounts": accounts, "work": {"general": {"normal": [f"{k}/mock" for k in accounts]}}, "critic": {"mode": "off"}}, self.settings))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git.run(self.repo, "init", "-q", "-b", "main")
        git.run(self.repo, "config", "user.email", "test@example.com")
        git.run(self.repo, "config", "user.name", "Test")
        (self.repo / "README.md").write_text("hola\n")
        git.commit_all(self.repo, "inicio")
        self.session = Session(self.repo)
        self.store = self.session.store
        self.addCleanup(self.session.close)
        self.agents()

    def agents(self, *rules: dict) -> None:
        self.script.write_text(json.dumps(list(rules)), encoding="utf-8")

    def idle_engine(self) -> engine.Engine:
        """One that does nothing by itself."""
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        return engine.Engine(self.repo, self.session.config, self.store, quota)

    def start_engine(self) -> engine.Engine:
        quota = Quota(self.session.config)
        self.addCleanup(quota.close)
        self.assertTrue(self.store.claim_supervisor())
        eng = engine.Engine(self.repo, self.session.config, self.store, quota)
        thread = threading.Thread(target=eng.serve, daemon=True)
        thread.start()

        def end():
            eng.stopping.set()
            thread.join(30)
        eng.end = end
        self.addCleanup(end)
        return eng

    def wait(self, condition, timeout=40, what="condition"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if value := condition():
                return value
            time.sleep(0.05)
        events = "\n".join(f"{e['kind']}: {e['text']}" for e in self.store.all("SELECT * FROM events ORDER BY id"))
        states = {t["key"]: (t["status"], t["reason"]) for t in self.store.all("SELECT * FROM tasks")}
        self.fail(f"Timed out waiting for {what}\n{states}\n{events}")

    def question(self, kind: str) -> dict:
        return self.wait(lambda: next((q for q in mail.open_questions(self.store) if q["kind"] == kind), None), what=f"question {kind}")

    def status(self, key: str) -> str:
        return self.store.find_task(self.store.last_run()["id"], key)["status"]

    def events(self, kind: str) -> list[str]:
        return [e["text"] for e in self.store.all("SELECT * FROM events WHERE kind=? ORDER BY id", kind)]

    def on_branch(self, path: str) -> str:
        return git.run(self.repo, "show", f"{self.store.last_run()['branch']}:{path}").stdout


def running(pid: int) -> bool:
    """Linux only. One that has ended counts as ended, even if nobody has collected it yet."""
    try:
        return bool(Path(f"/proc/{pid}/cmdline").read_bytes())
    except OSError:
        return False
