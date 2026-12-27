"""Where Flock keeps its data: bundled files, the user's home and each project's runtime state."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

_PKG = Path(__file__).resolve().parents[1]
DATA = _PKG / "_data" if (_PKG / "_data").is_dir() else _PKG.parent
STATE_DIR = ".flock"


def user_home() -> Path:
    """Accounts and quota are per user, shared by every project."""
    return Path(os.environ.get("FLOCK_HOME") or Path.home() / ".flock").expanduser()


def user_config() -> Path:
    return user_home() / "config.toml"


def project_config(root: Path) -> Path:
    return Path(root) / "flock.toml"


def state_dir(root: Path) -> Path:
    return Path(root) / STATE_DIR


def worktrees_dir(root: Path) -> Path:
    """Outside the repo, so linters, test runners and agents never climb into the parent checkout."""
    root = Path(root).resolve()
    digest = hashlib.sha1(str(root).lower().encode()).hexdigest()[:8]
    return user_home() / "worktrees" / f"{root.name[:24]}-{digest}"


def schema_path(name: str) -> Path:
    """The newest version of a bundled schema by its name, or the file of a pack by its path."""
    if name.endswith(".json"):
        return Path(name)
    return max((DATA / "schemas").glob(f"{name}.v*.json"), key=lambda f: int(f.name.split(".v")[1].split(".")[0]))


def roles_dirs(root: Path | None = None) -> list[Path]:
    """Later directories win, so a project can override a bundled role."""
    dirs = [DATA / "roles", user_home() / "roles"]
    if root is not None:
        dirs.append(Path(root) / "roles")
    return [d for d in dirs if d.is_dir()]


def packs_dirs(root: Path | None = None) -> list[Path]:
    dirs = [DATA / "packs", user_home() / "packs"]
    if root is not None:
        dirs.append(Path(root) / "packs")
    return [d for d in dirs if d.is_dir()]


def profiles_dirs() -> list[Path]:
    return [d for d in (DATA / "profiles", user_home() / "profiles") if d.is_dir()]


def code_stamp() -> str:
    """Changes when Flock itself is updated. Empty while the update is being copied."""
    app = Path(__file__).resolve().parents[2]
    try:
        files = [f.stat() for pattern in ("flock/**/*.py", "schemas/*.json", "packs/*/pack.json") for f in app.glob(pattern)]
    except OSError:
        return ""
    return f"{len(files)}:{max(f.st_mtime_ns for f in files)}:{sum(f.st_size for f in files)}" if files else ""
