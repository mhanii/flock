"""Atomic file writes, JSON helpers and small text utilities. Standard library only."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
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


def private_dir(path: Path) -> Path:
    """Create a folder that the other users of this computer cannot open: it has logs, prompts and settings. One that exists is left as it is."""
    path = Path(path)
    if not path.is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir(mode=0o700, exist_ok=True)
    return path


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


def fold(name: str) -> str:
    """Names that are the same file for a disk that does not tell capitals apart, as in macOS and Windows."""
    return unicodedata.normalize("NFKC", name).casefold()


def is_link(path: Path) -> bool:
    """A symbolic link or, in Windows, a junction, which anybody can make."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == 0xA0000003


def inside(root: Path, path: Path) -> bool:
    """Whether it is still in that folder after following its links. Those of a repository or an agent may lead to any file of the person."""
    try:
        return Path(path).resolve().is_relative_to(Path(root).resolve())
    except (OSError, RuntimeError):  # Links in a circle.
        return False


def own(root: Path, name: str | Path) -> Path:
    """A path of that folder where Flock is going to write or delete. Links on the way that lead out of it, or nowhere, are removed."""
    path = Path(root)
    for part in Path(name).parts:
        path = path / part
        if is_link(path) and not (path.exists() and inside(root, path)):
            path.unlink()
    return path


def place(root: Path, name: str | Path) -> Path:
    """The same for a file: its folder exists and nothing has its name, so that not even a hard link takes the text somewhere else."""
    path = own(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    return path


def tree(folder: Path, aside: tuple[str, ...] = ()) -> list[Path]:
    """The files of a piece of work, relative to its folder: not those of Flock, which start with a dot, nor those left `aside`, nor links to
    files of somewhere else."""
    return sorted(p.relative_to(folder) for p in folder.rglob("*") if p.is_file() and not p.relative_to(folder).parts[0].startswith(".")
                  and p.relative_to(folder).parts[0] not in aside and inside(folder, p))


def copy_tree(source: Path, target: Path, aside: tuple[str, ...] = (), clean: bool = False) -> None:
    """`clean`: also remove from the target what the source does not have."""
    names = tree(source, aside)
    for extra in set(tree(target, aside)) - set(names) if clean and names else ():
        (target / extra).unlink()
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copyfile(source / name, place(target, name))
