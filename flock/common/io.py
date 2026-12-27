"""Atomic file writes, JSON helpers and small text utilities. Standard library only."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import secrets
import sqlite3
import tempfile
import time
import unicodedata


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def iso(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(value: str | None) -> float | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (parsed if parsed.tzinfo else parsed.astimezone()).timestamp()


def atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:  # Windows: another process has the file open for a moment.
                if attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_json(path: Path, payload) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


@contextmanager
def locked(path: Path):
    """Only one process at a time reads and rewrites this shared file. The system lets go of it if its owner dies."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "ab") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            deadline = time.monotonic() + 10
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.02)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def database(path: Path, timeout: float) -> sqlite3.Connection:
    """Open a file that several processes share. Two that create it at once collide when they choose WAL, and there SQLite does not wait."""
    db = sqlite3.connect(path, timeout=timeout, check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    deadline = time.monotonic() + timeout
    while True:
        try:
            db.execute("PRAGMA journal_mode=WAL")
            return db
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() > deadline:
                db.close()
                raise
            time.sleep(0.02)


def find_json_object(text: str) -> dict | None:
    """Return the last complete top-level JSON object in a model answer, fenced or not."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except ValueError:
        pass
    decoder, found, idx = json.JSONDecoder(), None, text.find("{")
    while idx != -1:
        try:
            data, end = decoder.raw_decode(text, idx)
        except ValueError:
            idx = text.find("{", idx + 1)
            continue
        if isinstance(data, dict):
            found = data
        idx = text.find("{", end)
    return found


def new_id(prefix: str = "") -> str:
    return f"{prefix}{secrets.token_hex(4)}"


def slugify(text: str, limit: int = 32) -> str:
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()  # Accents go, their letters stay.
    slug = re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")
    return slug[:limit].strip("-") or "task"


def clip(text: str | None, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*(d|h|m|s)", re.I)
_UNIT = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(value: str) -> float:
    """'90s', '30m', '1h30m', '2d' -> seconds."""
    text = value.strip()
    parts = _DURATION.findall(text)
    if not parts or _DURATION.sub("", text).strip():
        raise ValueError(f"Duración no válida: {value!r}. Ejemplos: 90s, 30m, 1h30m")
    seconds = sum(float(n) * _UNIT[u.lower()] for n, u in parts)
    if seconds <= 0:
        raise ValueError("La duración debe ser mayor que cero")
    return seconds


def human_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, _ = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def human_tokens(n: int | None) -> str:
    n = n or 0
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}k" if n >= 1000 else str(n)


def tree(folder: Path, aside: tuple[str, ...] = ()) -> list[Path]:
    """The files of a piece of work, relative to its folder: not those of Flock, which start with a dot, nor those left `aside`."""
    return sorted(p.relative_to(folder) for p in folder.rglob("*") if p.is_file() and not p.relative_to(folder).parts[0].startswith(".")
                  and p.relative_to(folder).parts[0] not in aside)


def copy_tree(source: Path, target: Path, aside: tuple[str, ...] = (), clean: bool = False) -> None:
    """`clean`: also remove from the target what the source does not have."""
    names = tree(source, aside)
    for extra in set(tree(target, aside)) - set(names) if clean and names else ():
        (target / extra).unlink()
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target / name)
