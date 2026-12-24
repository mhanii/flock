"""Find the agent CLIs and the accounts that are already signed in on this computer."""
from __future__ import annotations

from pathlib import Path
import subprocess

from flock.adapters import registry
from flock.common import io, paths, proc

_SIGNED_IN = ("auth.json", ".credentials.json", ".claude.json")


def tools() -> dict[str, str | None]:
    """{tool: path or None}. The fake agent is not offered."""
    return {name: registry.find_command(name) for name in registry.manifests() if name != "mock"}


def accounts() -> dict[str, dict]:
    """Accounts to propose: one per installed CLI, or one per signed-in profile folder (~/.codex, ~/.codex-2...)."""
    found = {}
    for tool, command in tools().items():
        if not command:
            continue
        manifest = registry.get(tool)
        glob, variable = manifest.get("home_glob"), manifest.get("home_env")
        profiles = []
        if glob and variable:
            folders = [*sorted(Path.home().glob(glob)), *sorted((paths.user_home() / "accounts").glob(f"{tool}*"))]
            profiles = [f for f in folders if f.is_dir() and any((f / s).is_file() for s in _SIGNED_IN)]
        for folder in profiles:
            name = io.slugify(folder.name)
            env = {} if folder == Path.home() / f".{tool}" else {variable: _short(folder)}
            found[name] = {"tool": tool, **({"env": env} if env else {})}
        if not profiles and not (glob and variable):
            found[tool] = {"tool": tool}
    return found


def _short(folder: Path) -> str:
    try:
        return "~/" + folder.relative_to(Path.home()).as_posix()
    except ValueError:
        return folder.as_posix()


def new_account(tool: str, name: str) -> dict:
    """A second account of the same CLI lives in its own profile folder."""
    manifest = registry.get(tool)
    if not manifest.get("home_env"):
        raise ValueError(f"{manifest['title']} solo admite una cuenta por usuario del sistema")
    folder = paths.user_home() / "accounts" / name
    folder.mkdir(parents=True, exist_ok=True)
    return {"tool": tool, "env": {manifest["home_env"]: _short(folder)}}


def login(account: dict) -> int:
    """The CLI's own sign-in, in this terminal. Flock never sees the credentials."""
    manifest = registry.get(account["tool"])
    command = registry.find_command(account["tool"], account.get("command"))
    if not command:
        raise ValueError(f"{manifest['title']} no está instalado")
    env = proc.clean_env(account.get("env"), drop_store_aliases=manifest.get("drop_store_aliases", False))
    return subprocess.run([command, *manifest.get("login_args", [])], env=env).returncode


def best_model(tool: str, models: list[str]) -> str:
    """The manifest's suggestion if the account offers it, else the first model it lists."""
    suggested = registry.get(tool).get("suggested_models") or []
    return next((m for m in suggested if not models or m in models), models[0] if models else "")
