"""How much each subscription has left. Shared by all of the user's projects.

Two sources: readings (from the CLIs, or typed by the user) and a circuit breaker that opens when a
provider answers 429. Limits are tracked per account and per pool of models, because some plans meter
model families apart.
"""
from __future__ import annotations

from contextlib import closing
import os
import sqlite3
import threading
import time

from flock.adapters import registry
from flock.common import io, paths, proc

SLOT_S = 90  # A slot that nobody renews for this long belongs to a supervisor that hung.
MIN_WAIT_S = 5  # Some providers ask for milliseconds. Starting an agent takes longer than that.
LONGEST_WAIT_S = 6 * 3600
FRESH_S = 30 * 60  # An older automatic reading only counts until its window resets.

_SCHEMA = """
CREATE TABLE IF NOT EXISTS windows (
  account TEXT, pool TEXT, window TEXT, used_pct REAL, resets_at REAL, updated_at REAL,
  PRIMARY KEY (account, pool, window));
CREATE TABLE IF NOT EXISTS breaker (
  account TEXT, pool TEXT, failures INTEGER, cooldown_until REAL, last_error TEXT,
  PRIMARY KEY (account, pool));
CREATE TABLE IF NOT EXISTS usage (
  ts REAL, account TEXT, pool TEXT, model TEXT, project TEXT, input INTEGER, cached INTEGER, output INTEGER, cost REAL);
CREATE INDEX IF NOT EXISTS usage_by_account ON usage (account, pool, ts);
CREATE TABLE IF NOT EXISTS slots (id TEXT PRIMARY KEY, account TEXT, pid INTEGER, project TEXT, until REAL);
CREATE TABLE IF NOT EXISTS probes (account TEXT PRIMARY KEY, at REAL, error TEXT, models TEXT);
"""


def typed_window(w: dict, now: float) -> tuple[float, float, float | None]:
    """Where a limit written by the person is now: (% used when its count began, when that was, when it starts again)."""
    hours = float(w.get("hours", 0) or 0)
    used, since, resets = float(w.get("used_pct", 0)), io.parse_iso(w.get("set_at")) or 0.0, io.parse_iso(w.get("resets_at"))
    if hours and not resets:  # Nobody said when it starts again: it began when it was written, or it slides.
        resets, since = (since + hours * 3600, since) if since else (None, now - hours * 3600)
    if resets and resets <= now:
        used, since = 0.0, resets
        if hours:
            cycles = int((now - resets) // (hours * 3600))
            since = resets + cycles * hours * 3600
            resets = since + hours * 3600
        else:
            resets = None
    return used, since, resets


class Quota:
    def __init__(self, config: dict, path=None):
        self.config = config
        path = path or paths.user_home() / "quota.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, timeout=15, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        for left in range(100, -1, -1):  # SQLite does not wait for its lock to change this mode, and two projects may open it at once.
            try:
                self._db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError:
                if not left:
                    raise
                time.sleep(0.1)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _all(self, sql: str, *args) -> list[sqlite3.Row]:
        with self._lock, closing(self._db.execute(sql, args)) as cur:
            return cur.fetchall()

    # -------------------------------------------------------------- writing
    def record_windows(self, account: str, rows: list[dict], now: float | None = None) -> None:
        now = now or time.time()
        fullest = {(r["pool"], r["window"]): r for r in sorted(rows, key=lambda r: r["used_pct"])}  # Two may have the same name.
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("DELETE FROM windows WHERE account=?", (account,))
                self._db.executemany(
                    "INSERT INTO windows VALUES (?,?,?,?,?,?)",
                    [(account, r["pool"], r["window"], r["used_pct"], r.get("resets_at") or 0, now) for r in fullest.values()])
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def record_probe(self, account: str, error: str = "", models: list[str] | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO probes VALUES (?,?,?,?) ON CONFLICT(account) DO UPDATE SET at=excluded.at, "
                "error=excluded.error, models=CASE WHEN excluded.models='' THEN models ELSE excluded.models END",
                (account, time.time(), error, "\n".join(models or [])))

    def record_usage(self, account: str, pool: str, model: str, project: str, input: int, cached: int,
                     output: int, cost: float) -> None:
        with self._lock:
            self._db.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?,?,?)",
                             (time.time(), account, pool, model, project, input, cached, output, cost))

    def trip(self, account: str, pool: str, error: str, retry_after_s: float | None = None) -> float:
        """Open the breaker. Without a hint from the provider, wait 1, 2, 4... minutes, up to 6 hours."""
        now = time.time()
        row = self._all("SELECT failures, cooldown_until FROM breaker WHERE account=? AND pool=?", account, pool)
        failures, before = (row[0]["failures"], row[0]["cooldown_until"]) if row else (0, 0.0)
        if now - before > LONGEST_WAIT_S:  # That was another limit.
            failures = 0
        if before <= now:  # Otherwise, an agent that was already working has met the same limit.
            failures += 1
        wait = retry_after_s if retry_after_s and retry_after_s > 0 else 60 * 2 ** min(failures - 1, 10)
        until = max(before, now + min(LONGEST_WAIT_S, max(MIN_WAIT_S, wait)))
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO breaker VALUES (?,?,?,?,?)",
                             (account, pool, failures, until, io.clip(error, 240)))
        return until

    def reset_breaker(self, account: str, pool: str) -> None:
        """A turn went well. A pause that is still on stays: that turn began before it."""
        with self._lock:
            self._db.execute("DELETE FROM breaker WHERE account=? AND pool=? AND cooldown_until<=?", (account, pool, time.time()))

    def forget(self, account: str) -> None:
        """Someone signed in again, maybe as another person: its limits and models are to be read again."""
        with self._lock:
            for table in ("breaker", "windows", "probes"):
                self._db.execute(f"DELETE FROM {table} WHERE account=?", (account,))

    # -------------------------------------------------------------- who is using each account, in any project
    def busy(self) -> dict[str, int]:
        """Agents at work now, by account. The slots of a supervisor that died do not count."""
        now, out, alive = time.time(), {}, {}
        for r in self._all("SELECT account, pid, until FROM slots"):
            if r["until"] > now and alive.setdefault(r["pid"], proc.alive(r["pid"])):
                out[r["account"]] = out.get(r["account"], 0) + 1
        return out

    def acquire(self, account: str, limit: int, project: str = "") -> str | None:
        """Take one of the account's slots, or None if another supervisor took the last one."""
        slot = io.new_id("s-")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = self._db.execute("SELECT id, account, pid, until FROM slots").fetchall()
                gone = [r["id"] for r in rows if r["until"] <= time.time() or not proc.alive(r["pid"])]
                self._db.executemany("DELETE FROM slots WHERE id=?", [(i,) for i in gone])
                free = sum(r["account"] == account and r["id"] not in gone for r in rows) < limit
                if free:
                    self._db.execute("INSERT INTO slots VALUES (?,?,?,?,?)", (slot, account, os.getpid(), project, time.time() + SLOT_S))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return slot if free else None

    def renew(self, slots: dict[str, str], project: str = "") -> None:
        """Say that these are still in use: {slot: account}. After the computer sleeps, they come back."""
        with self._lock:
            self._db.executemany("INSERT OR REPLACE INTO slots VALUES (?,?,?,?,?)",
                                 [(s, a, os.getpid(), project, time.time() + SLOT_S) for s, a in slots.items()])

    def release(self, slot: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM slots WHERE id=?", (slot,))

    # -------------------------------------------------------------- reading
    def models(self, account: str) -> list[str]:
        row = self._all("SELECT models FROM probes WHERE account=?", account)
        return [m for m in (row[0]["models"] or "").split("\n") if m] if row else []

    def offers(self, account: str, model: str) -> bool:
        """False only if the CLI listed this account's models and this one is not there. A name without its effort
        ('gemini-4-hydrogen' for 'gemini-4-hydrogen-high') counts as listed."""
        tool = self.config["accounts"].get(account, {}).get("tool")
        if not model or not tool or not registry.get(tool).get("usage_probe"):  # Without a probe, they are only suggestions.
            return True
        known = self.models(account)
        return not known or any(m == model or m.startswith(model + "-") for m in known)

    def probe_age(self, account: str) -> float:
        row = self._all("SELECT at FROM probes WHERE account=?", account)
        age = time.time() - row[0]["at"] if row else -1
        return age if age >= 0 else float("inf")  # The clock was ahead when it was read.

    def _spent(self, account: str, pool: str, since: float) -> int:
        """Tokens that count towards a manual limit: new input and output. Cached input is not counted."""
        row = self._all("SELECT SUM(input - cached + output) AS n FROM usage WHERE account=? AND ts>=? "
                        "AND (?='default' OR pool=?)", account, since, pool, pool)
        return int(row[0]["n"] or 0)

    def _manual(self, account: str, now: float) -> list[dict]:
        out = []
        for w in self.config["accounts"].get(account, {}).get("windows", []):
            pool = w.get("pool", "default")
            used, since, resets = typed_window(w, now)
            if w.get("limit_tokens"):
                used += 100.0 * self._spent(account, pool, since) / float(w["limit_tokens"])
            out.append({"account": account, "pool": pool, "window": w.get("name", "manual"),
                        "used_pct": min(100.0, used), "resets_at": resets or 0, "source": "manual", "stale": False})
        return out

    def windows(self, account: str, now: float | None = None) -> list[dict]:
        now = now or time.time()
        mode = self.config["accounts"].get(account, {}).get("quota", "auto")
        auto = []
        if mode != "manual":
            for r in self._all("SELECT * FROM windows WHERE account=? ORDER BY pool, window", account):
                over = bool(r["resets_at"]) and r["resets_at"] <= now
                auto.append({"account": account, "pool": r["pool"], "window": r["window"],
                             "used_pct": 0.0 if over else r["used_pct"], "resets_at": 0 if over else r["resets_at"],
                             "source": "auto", "stale": now - r["updated_at"] > FRESH_S})
        if mode == "auto" or (mode == "hybrid" and auto and not all(r["stale"] for r in auto)):
            return auto
        return self._manual(account, now) or auto

    def ceiling(self, account: str) -> float:
        """How far Flock may use an account: what the person set for it, or all but the general reserve."""
        own = self.config["accounts"].get(account, {}).get("use_up_to")
        return float(own if own is not None else 100 - float(self.config["quota"]["reserve_pct"]))

    def check(self, account: str, pool: str, now: float | None = None) -> tuple[bool, float, str, float]:
        """(available, wake time if not, reason, % left in the tightest window)."""
        now = now or time.time()
        for r in self._all("SELECT * FROM breaker WHERE account=? AND pool=?", account, pool):
            if r["cooldown_until"] > now:
                return False, r["cooldown_until"], f"límite del proveedor: {r['last_error']}", 0.0
        ceiling = self.ceiling(account)
        left, wake, reason = 100.0, 0.0, ""
        for w in self.windows(account, now):
            if w["pool"] not in (pool, "default"):
                continue
            if w["stale"] and not w["resets_at"]:
                continue  # Old, and it does not say until when it holds. If it still does, the provider will say so.
            left = min(left, 100.0 - w["used_pct"])
            if w["used_pct"] >= ceiling:
                wake = max(wake, w["resets_at"] or now + 900)
                reason = f"{w['window']} al {w['used_pct']:.0f}%, tope {ceiling:.0f}%"
        return not reason, wake, reason, left

    def snapshot(self) -> list[dict]:
        """One entry per account, for the CLI and the dashboard."""
        now, out = time.time(), []
        for name, account in self.config["accounts"].items():
            probe = self._all("SELECT at, error FROM probes WHERE account=?", name)
            breakers = [dict(r) for r in self._all(
                "SELECT pool, cooldown_until, last_error FROM breaker WHERE account=? AND cooldown_until>?", name, now)]
            day = self._all("SELECT SUM(input) i, SUM(cached) c, SUM(output) o, SUM(cost) usd, COUNT(*) n FROM usage "
                            "WHERE account=? AND ts>?", name, now - 86400)[0]
            out.append({
                "account": name, "tool": account["tool"], "enabled": account.get("enabled", True),
                "billing": account.get("billing", "subscription"), "mode": account.get("quota", "auto"),
                "windows": self.windows(name, now), "breakers": breakers, "use_up_to": self.ceiling(name),
                "max_parallel": int(account.get("max_parallel", 2)),
                "checked_at": probe[0]["at"] if probe else None, "error": probe[0]["error"] if probe else "",
                "models": self.models(name),
                "last_24h": {"turns": day["n"], "input": day["i"] or 0, "cached": day["c"] or 0,
                             "output": day["o"] or 0, "usd": round(day["usd"] or 0, 4)}})
        return out
