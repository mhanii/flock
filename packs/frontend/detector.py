"""Impeccable's own detector: a program without a model that finds the marks of generated design. Optional, and never blocks."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import sys
from urllib.request import urlopen

from flock.common import gate, io, paths, proc

import skills

SCRIPTS = skills.HOME / "impeccable" / "scripts"
RELEASES = "https://github.com/pbakaus/impeccable/releases/download"
# DESIGN.md already decided type and color, and slop_lint already covers gradients, hype words and hierarchy.
NOT_ITS_CALL = {"overused-font", "cream-palette", "ai-color-palette", "gradient-text", "marketing-buzzword", "oversized-h1", "italic-serif-display",
                "extreme-negative-tracking", "flat-type-hierarchy", "low-contrast", "broken-image"}


def _asset() -> tuple[str, str, str] | None:
    """Version, file name and expected hash for this computer, from the list that travels with the skill."""
    system = {"win32": "windows", "linux": "linux", "darwin": "darwin"}.get(sys.platform)
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    name = "impeccable-windows-x64.exe" if system == "windows" else f"impeccable-{system}-{arch}"
    version = (SCRIPTS / "VERSION").read_text(encoding="utf-8").strip()
    for line in (SCRIPTS / "engine-checksums.txt").read_text(encoding="utf-8").splitlines():
        if line.split()[:2] == [version, name]:
            return version, name, line.split()[2]
    return None


def program() -> Path | None:
    asset = _asset()
    file = paths.user_home() / "impeccable" / asset[0] / asset[1] if asset else None
    return file if file and file.is_file() else None


def install() -> bool:
    """Download it once, and keep it only if it is exactly the file its authors published."""
    asset = _asset()
    if not asset or program():
        return bool(asset)
    version, name, expected = asset
    try:
        with urlopen(f"{RELEASES}/engine-v{version}/{name}", timeout=120) as answer:
            data = answer.read()
    except OSError as exc:
        print(f"No se ha podido descargar el detector de Impeccable: {exc}")
        return False
    if hashlib.sha256(data).hexdigest() != expected:
        print("El detector de Impeccable no coincide con la huella publicada. No se instala.")
        return False
    file = paths.user_home() / "impeccable" / version / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    file.chmod(0o755)
    return True


def scan(workspace: Path, files: list[Path]) -> list[dict]:
    """Its findings as advice. Without the program, or if it fails, nothing."""
    engine = program()
    if not engine or not files:
        return []
    names = [f.relative_to(workspace).as_posix() for f in files][:150]
    env = proc.clean_env({"IMPECCABLE_HOME": str(engine.parents[1]), "DO_NOT_TRACK": "1", "IMPECCABLE_OFFLINE": "1"})
    try:
        done = proc.run([str(engine), "detect", "--json", "--no-advisory", "--no-inline-ignores", *names], cwd=workspace, timeout=40, env=env)
        found = json.loads(done.output[done.output.index("["): done.output.rindex("]") + 1])
    except (OSError, ValueError):
        return []
    out = []
    for item in found:
        rule = str(item.get("antipattern") or item.get("id") or "")
        if rule and rule not in NOT_ITS_CALL:
            file = str(item.get("file") or "")
            file = Path(os.path.relpath(file, workspace)).as_posix() if os.path.isabs(file) else file
            out.append(gate.issue(f"impeccable:{rule}", io.clip(f"{item.get('name') or rule}: {item.get('snippet') or ''}", 200), severity="P1",
                                  file=file or None, line=item.get("line") or None, fix_hint=io.clip(str(item.get("description") or ""), 240)))
    return out
