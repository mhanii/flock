"""Declarative CLI manifests. Provider flags live in manifests/*.json and nowhere else."""
from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from flock.common import io, paths, proc, schema

MANIFESTS = Path(__file__).with_name("manifests")


@lru_cache(maxsize=None)
def manifests() -> dict[str, dict]:
    """Bundled manifests, plus the user's own in ~/.flock/tools."""
    found = {}
    for folder in (MANIFESTS, paths.user_home() / "tools"):
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
            data = json.loads(path.read_text(encoding="utf-8"))
            problems = schema.check(data, "adapter_manifest")
            if problems:
                raise ValueError(f"Adaptador no válido {path.name}: {'; '.join(problems[:3])}")
            found[data["id"]] = data
    return found


def get(tool: str) -> dict:
    try:
        return manifests()[tool]
    except KeyError:
        raise ValueError(f"Herramienta desconocida '{tool}'. Disponibles: {', '.join(manifests())}") from None


def _codex_from_store() -> str | None:
    """The Codex desktop app bundles the CLI, but does not add it to PATH."""
    if os.name != "nt":
        return None
    cache = paths.user_home() / "cache.json"
    known = io.read_json(cache, {}) or {}
    if known.get("codex") and Path(known["codex"]).is_file():
        return known["codex"]
    try:
        location = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-AppxPackage OpenAI.Codex).InstallLocation"],
            capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    exe = Path(location) / "app" / "resources" / "codex.exe" if location else None
    if exe is None or not exe.is_file():
        return None
    io.write_json(cache, {**known, "codex": str(exe)})
    return str(exe)


def find_command(tool: str, override: str | None = None) -> str | None:
    """Absolute path of the CLI, or None if it is not installed."""
    command = override or get(tool)["command"]
    if command == "{python}":
        return sys.executable
    path, unwanted = os.environ.get("PATH", ""), get(tool).get("not_in")
    if unwanted:
        path = os.pathsep.join(p for p in path.split(os.pathsep) if unwanted not in p.lower())
    found = proc.which(os.path.expanduser(command), path)
    if found:
        return found
    home = Path.home()
    for folder in (home / ".local/bin", home / f".{tool}/bin", home / "AppData/Roaming/npm",
                   home / f"AppData/Local/{tool}/bin"):
        found = shutil.which(command, path=str(folder)) if folder.is_dir() else None
        if found:
            return found
    return _codex_from_store() if tool == "codex" and not override else None


def pool_for(tool: str, model: str) -> str:
    """Name of the quota pool a model draws from. Some plans meter model families apart."""
    pools = get(tool).get("pools") or []
    for pool in pools:
        if re.search(pool["match"], model or "", re.I):
            return pool["name"]
    return pools[0]["name"] if pools else "default"


@lru_cache(maxsize=64)
def _version(command: str, stamp: float) -> tuple[int, ...] | None:
    """What the program says that it is. `stamp` changes when it is updated."""
    try:
        said = proc.run([command, "--version"], cwd=tempfile.gettempdir(), timeout=20, env=proc.clean_env()).output
    except OSError:
        return None
    found = re.search(r"\b\d+(?:\.\d+)+", said)
    return tuple(map(int, found[0].split("."))) if found else None


def for_installed(manifest: dict, command: str) -> dict:
    """The manifest as the installed version understands it. If it does not say which one it is, as the latest."""
    older = manifest.get("older_groups")
    if not older:
        return manifest
    try:
        version = _version(command, os.stat(command).st_mtime)
    except OSError:
        return manifest
    groups = dict(manifest["groups"])
    for before, changed in older.items():
        if version and version < tuple(map(int, before.split("."))):
            groups |= changed
    return {**manifest, "groups": groups}


_SLOT = re.compile(r"\{([a-z_]+)\}")


def build_argv(manifest: dict, command: str, *, permission: str, values: dict, images: list[str]) -> list[str]:
    """Expand a manifest. A group whose value is empty disappears together with its flag."""
    def fill(text: str, extra: dict | None = None) -> str:
        table = {**values, **(extra or {})}
        return _SLOT.sub(lambda m: str(table[m[1]]) if m[1] in table else m[0], text)

    argv = [command]
    needs = {"model": "model", "effort": "effort", "schema": "schema_file", "resume": "session"}
    for token in manifest["argv"]:
        slot = _SLOT.fullmatch(token)
        name = slot[1] if slot else None
        if name == "permissions":
            argv += [fill(arg) for arg in manifest["permission_modes"][permission]]
        elif name == "windows":
            argv += manifest["groups"].get("windows", []) if os.name == "nt" else []
        elif name == "images":
            argv += [fill(arg, {"image": img}) for img in images for arg in manifest["groups"].get("images", [])]
        elif name in manifest["groups"]:
            if name not in needs or values.get(needs[name]):
                argv += [fill(arg) for arg in manifest["groups"][name]]
        elif name and name in needs:
            continue  # The CLI has no flag for it.
        else:
            argv.append(fill(token))
    return argv
