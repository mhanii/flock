"""Every project where Flock has been used, so that one panel can show them all."""
from __future__ import annotations

import hashlib
from pathlib import Path
import time

from flock.common import io, paths


def _file() -> Path:
    return paths.user_home() / "projects.json"


def ident(root: Path) -> str:
    return hashlib.sha1(str(Path(root).resolve()).lower().encode()).hexdigest()[:10]


def _read() -> dict[str, dict]:
    saved = io.read_json(_file(), {})
    return {k: v for k, v in saved.items() if isinstance(v, dict) and v.get("path")} if isinstance(saved, dict) else {}


def register(root: Path) -> str:
    """Remember a project. Written only when something changes: this runs with every command."""
    root, found = Path(root).resolve(), _read()
    key, old = ident(root), found.get(ident(root))
    if not old or time.time() - old.get("seen", 0) > 3600:
        io.write_json(_file(), {**found, key: {"path": str(root), "name": root.name, "seen": time.time()}})
    return key


def listing() -> list[dict]:
    """Newest first. One whose folder is not there now (a USB drive, a deleted project) says so and stays."""
    return sorted(({"id": k, **v, "here": (Path(v["path"]) / ".git").exists()} for k, v in _read().items()), key=lambda p: -p.get("seen", 0))


def forget(key: str) -> None:
    """Take it off the list. Its files and its history stay where they are."""
    found = _read()
    if found.pop(key, None):
        io.write_json(_file(), found)
