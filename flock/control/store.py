"""The project's shared state: runs, tasks, mail, timers and history in one SQLite file.

The supervisor, the CLI and the dashboard are separate processes that only meet here. WAL mode and
short transactions keep them out of each other's way on every platform.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

from flock.common import git, io, paths, proc

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, kind TEXT, goal TEXT, title TEXT, status TEXT, level TEXT, base_branch TEXT, base_sha TEXT,
  branch TEXT, worktree TEXT, summary TEXT, plan_session TEXT, reviewed INTEGER DEFAULT 0, prepared TEXT DEFAULT '[]',
  budget_usd REAL, warned INTEGER DEFAULT 0, created_at REAL, finished_at REAL, place REAL);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, run_id TEXT, key TEXT, title TEXT, what TEXT, kind TEXT DEFAULT 'general',
  difficulty TEXT DEFAULT 'normal', acceptance TEXT DEFAULT '[]', scope TEXT DEFAULT '[]',
  depends_on TEXT DEFAULT '[]', verify TEXT DEFAULT '[]', role TEXT, packs TEXT DEFAULT '[]', preview TEXT, route TEXT,
  status TEXT, reason TEXT DEFAULT '', wake_at REAL DEFAULT 0, attempt INTEGER DEFAULT 0, same_errors INTEGER DEFAULT 0,
  fingerprint TEXT DEFAULT '', scope_strikes INTEGER DEFAULT 0, escalated INTEGER DEFAULT 0, failure TEXT DEFAULT '',
  note TEXT DEFAULT '', summary TEXT DEFAULT '', worktree TEXT, branch TEXT, base_sha TEXT, head_sha TEXT, session_id TEXT,
  session_account TEXT, account TEXT, model TEXT, pid INTEGER, step TEXT DEFAULT '', step_at REAL, started_at REAL,
  updated_at REAL, position INTEGER, UNIQUE (run_id, key));
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, run_id TEXT, task_id TEXT, type TEXT, kind TEXT DEFAULT '', sender TEXT, recipient TEXT, text TEXT,
  artifact TEXT, urgent INTEGER DEFAULT 0, options TEXT DEFAULT '[]', reply_to TEXT, answer TEXT, created_at REAL,
  delivered_at REAL, closed_at REAL);
CREATE INDEX IF NOT EXISTS mail ON messages (run_id, recipient, delivered_at);
CREATE TABLE IF NOT EXISTS timers (id TEXT PRIMARY KEY, run_id TEXT, recipient TEXT, text TEXT, urgent INTEGER, due_at REAL);
CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY, ts REAL, run_id TEXT, task_id TEXT, kind TEXT, account TEXT, tool TEXT, model TEXT, effort TEXT,
  billing TEXT, input INTEGER, cached INTEGER, output INTEGER, usd REAL, duration_s REAL, outcome TEXT, escalated INTEGER,
  context INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS gates (
  id INTEGER PRIMARY KEY, ts REAL, run_id TEXT, task_id TEXT, gate TEXT, verdict TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS chats (
  id INTEGER PRIMARY KEY, run_id TEXT, task_id TEXT, kind TEXT, account TEXT, tool TEXT, model TEXT, log TEXT, log_from INTEGER,
  log_to INTEGER, started_at REAL, ended_at REAL, outcome TEXT);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, run_id TEXT, task_id TEXT, kind TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
_JSON = {"acceptance", "scope", "depends_on", "verify", "packs", "preview", "options", "prepared", "result"}

ACTIVE_RUN = ("planning", "awaiting_plan", "running", "review", "paused")
# A task in one of these states is finished, for better or worse.
CLOSED = ("done", "failed", "cancelled")
WAKING_S = 1.5


def _decode(row: sqlite3.Row) -> dict:
    out = dict(row)
    for key in _JSON & out.keys():
        out[key] = json.loads(out[key]) if out[key] else None
    return out


def _tracked(root: Path) -> bool:
    """Whether Flock's folder, or a link with its name, came with the repository. Flock keeps it out of Git."""
    names = git.run(root, "ls-files", "-z", "--", ":(top,icase).floc*", check=False).stdout.split("\0")
    return any(io.fold(n.split("/")[0]) == paths.STATE_DIR for n in names)


class Store:
    UNQUEUED = "Quitado de la cola"  # The summary of a job that never began.

    def __init__(self, root: Path):
        self.root = Path(root)
        folder = paths.state_dir(self.root)
        if self.root.is_dir() and _tracked(self.root):  # Its database says which commands to run and which folders to delete.
            raise ValueError(f"La carpeta {paths.STATE_DIR} viene guardada en el Git de este proyecto, y Flock no usa datos que haya escrito otro. "
                             f"Quítala con: git rm -r {paths.STATE_DIR} (si es tuya y quieres conservarla, añade --cached), y guarda el cambio con git commit")
        io.private_dir(folder)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(folder / "flock.db", timeout=20, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)
        have = {r["name"] for r in self._db.execute("PRAGMA table_info(tasks)")}
        for column, default in (("kind", "general"), ("difficulty", "normal")):  # Projects started with 0.1.0.
            if column not in have:
                self._db.execute(f"ALTER TABLE tasks ADD COLUMN {column} TEXT DEFAULT '{default}'")

        if "place" not in {r["name"] for r in self._db.execute("PRAGMA table_info(runs)")}:
            self._db.execute("ALTER TABLE runs ADD COLUMN place REAL")
        if "context" not in {r["name"] for r in self._db.execute("PRAGMA table_info(turns)")}:
            self._db.execute("ALTER TABLE turns ADD COLUMN context INTEGER DEFAULT 0")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -------------------------------------------------------------- basics
    @contextmanager
    def tx(self):
        """One atomic change across processes. Nested use joins the outer transaction."""
        with self._lock:
            if self._db.in_transaction:
                yield
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def all(self, sql: str, *args) -> list[dict]:
        with self._lock, closing(self._db.execute(sql, args)) as cur:
            return [_decode(r) for r in cur.fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def execute(self, sql: str, *args) -> int:
        with self._lock, closing(self._db.execute(sql, args)) as cur:
            return cur.rowcount

    def insert(self, table: str, **values) -> None:
        values = {k: json.dumps(v, ensure_ascii=False) if k in _JSON and v is not None else v for k, v in values.items()}
        self.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                     *values.values())

    def update(self, table: str, row_id: str, **values) -> None:
        if table == "tasks":
            values.setdefault("updated_at", time.time())
        values = {k: json.dumps(v, ensure_ascii=False) if k in _JSON and v is not None else v for k, v in values.items()}
        self.execute(f"UPDATE {table} SET {', '.join(k + '=?' for k in values)} WHERE id=?", *values.values(), row_id)

    def meta(self, key: str, value: str | None = None) -> str | None:
        if value is not None:
            self.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", key, value)
            return value
        row = self.one("SELECT value FROM meta WHERE key=?", key)
        return row["value"] if row else None

    # -------------------------------------------------------------- runs and tasks
    def run(self, run_id: str) -> dict | None:
        return self.one("SELECT * FROM runs WHERE id=?", run_id)

    def active_run(self) -> dict | None:
        marks = ",".join("?" * len(ACTIVE_RUN))
        return self.one(f"SELECT * FROM runs WHERE status IN ({marks}) ORDER BY created_at DESC LIMIT 1", *ACTIVE_RUN)

    def last_run(self) -> dict | None:
        """The open job or, without one, the last that began. One that was taken out of the queue never did."""
        return self.active_run() or self.one("SELECT * FROM runs WHERE status!='queued' AND summary IS NOT ? ORDER BY created_at DESC LIMIT 1", self.UNQUEUED)

    def queue(self) -> list[dict]:
        """Jobs that wait for the open one to end, in order."""
        return self.all("SELECT * FROM runs WHERE status='queued' ORDER BY place, created_at")

    def tasks(self, run_id: str) -> list[dict]:
        return self.all("SELECT * FROM tasks WHERE run_id=? ORDER BY position", run_id)

    def task(self, task_id: str) -> dict | None:
        return self.one("SELECT * FROM tasks WHERE id=?", task_id)

    def find_task(self, run_id: str, key: str) -> dict | None:
        return self.one("SELECT * FROM tasks WHERE run_id=? AND key=?", run_id, key.lstrip("@").lower())

    def add_task(self, run_id: str, spec: dict, **extra) -> str:
        task_id = io.new_id("t-")
        count = self.one("SELECT COUNT(*) n FROM tasks WHERE run_id=?", run_id)["n"]
        fields = {k: spec.get(k) for k in ("key", "title", "what", "role", "preview", "route")}
        fields |= {"kind": spec.get("kind") or "general", "difficulty": spec.get("difficulty") or "normal"}
        lists = {k: spec.get(k) or [] for k in ("acceptance", "scope", "depends_on", "verify", "packs")}
        self.insert("tasks", id=task_id, run_id=run_id, position=count, status="pending", updated_at=time.time(),
                    **fields, **lists, **extra)
        return task_id

    def interfaces(self, run_id: str, value: list[str] | None = None) -> list[str]:
        """What the plan says that several tasks must agree on."""
        return json.loads(self.meta(f"interfaces:{run_id}", None if value is None else json.dumps(value, ensure_ascii=False)) or "[]")

    def event(self, kind: str, text: str, run_id: str | None = None, task_id: str | None = None) -> None:
        self.insert("events", ts=time.time(), run_id=run_id, task_id=task_id, kind=kind, text=io.clip(text, 600))

    # A turn while it happens. `turns` has it when it ends, with what it cost.
    def open_chat(self, log: Path | None, **values) -> int:
        return self.one("INSERT INTO chats (run_id, task_id, kind, account, tool, model, log, log_from, started_at) VALUES (?,?,?,?,?,?,?,?,?) RETURNING id",
                        *(values[k] for k in ("run_id", "task_id", "kind", "account", "tool", "model")), str(log) if log else None,
                        log.stat().st_size if log and log.is_file() else 0, time.time())["id"]

    def close_chat(self, chat: int, outcome: str) -> None:
        log = self.one("SELECT log FROM chats WHERE id=?", chat)["log"]
        size = os.path.getsize(log) if log and os.path.isfile(log) else 0
        self.execute("UPDATE chats SET ended_at=?, outcome=?, log_to=? WHERE id=?", time.time(), outcome, size, chat)

    def spent(self, run_id: str) -> dict:
        """usd counts only API accounts: a subscription turn does not cost money."""
        return self.one(
            "SELECT COUNT(*) turns, COALESCE(SUM(input),0) input, COALESCE(SUM(cached),0) cached, "
            "COALESCE(SUM(output),0) output, COALESCE(SUM(CASE WHEN billing='api' THEN usd END),0) usd, "
            "COALESCE(SUM(usd),0) equivalent_usd FROM turns WHERE run_id=?", run_id)

    def has_timers(self) -> bool:
        return self.one("SELECT 1 x FROM timers LIMIT 1") is not None

    # -------------------------------------------------------------- supervisor
    def claim_supervisor(self) -> bool:
        """Only one supervisor per project. A dead one is replaced."""
        pid = int(self.meta("supervisor") or 0)
        patience = time.time() + WAKING_S
        while pid and pid != os.getpid() and proc.alive(pid) and not self.supervisor_alive() and time.time() < patience:
            time.sleep(0.1)  # It is not dead: perhaps the computer has just woken up, and it is about to say so.
        with self.tx():
            pid = int(self.meta("supervisor") or 0)
            if pid and pid != os.getpid() and proc.alive(pid) and time.time() - float(self.meta("beat") or 0) < 30:
                return False
            self.meta("supervisor", str(os.getpid()))
            self.meta("beat", str(time.time()))
            return True

    def keep_supervisor(self) -> bool:
        """Say that this one is still at work. False if another one took its place."""
        with self.tx():
            if self.meta("supervisor") != str(os.getpid()):
                return False
            self.meta("beat", str(time.time()))
            return True

    def release_supervisor(self) -> None:
        if self.meta("supervisor") == str(os.getpid()):
            self.meta("supervisor", "0")

    def supervisor_alive(self) -> bool:
        pid = int(self.meta("supervisor") or 0)
        return bool(pid) and proc.alive(pid) and time.time() - float(self.meta("beat") or 0) < 30
