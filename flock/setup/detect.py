"""Find the agent CLIs and the accounts that are already signed in on this computer."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess

from flock.adapters import registry
from flock.common import io, paths, proc

_AGY = ".gemini/antigravity-cli/antigravity-oauth-token"
_SIGNED_IN = ("auth.json", ".credentials.json", ".claude.json", _AGY, _AGY + "-unified")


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
        extra, glob = manifest.get("profile_env"), manifest.get("home_glob")
        if not (extra and glob):  # The CLI does not say where its main login is: offer it, and the probe will tell.
            found[tool] = {"tool": tool}
        if extra:
            folders = [*(sorted(Path.home().glob(glob)) if glob else []), *sorted((paths.user_home() / "accounts").glob(f"{tool}*"))]
            for folder in folders:
                if folder.is_dir() and any((folder / s).is_file() for s in _SIGNED_IN):
                    main = folder == Path.home() / f".{tool}"
                    found[io.slugify(folder.name)] = {"tool": tool, **({} if main else {"env": _profile(extra, folder)})}
    return found


def _profile(variables: dict[str, str], folder: Path) -> dict[str, str]:
    return {name: value.replace("{profile}", _short(folder)) for name, value in variables.items()}


def _short(folder: Path) -> str:
    try:
        return "~/" + folder.relative_to(Path.home()).as_posix()
    except ValueError:
        return folder.as_posix()


def new_account(tool: str, name: str) -> dict:
    """A second account of the same CLI lives in its own profile folder."""
    manifest = registry.get(tool)
    if not manifest.get("profile_env"):
        raise ValueError(f"{manifest['title']} solo admite una cuenta por usuario del sistema")
    folder = paths.user_home() / "accounts" / name
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)  # Some CLIs keep their login here as a plain file.
    return {"tool": tool, "env": _profile(manifest["profile_env"], folder)}


def has_profile(name: str) -> bool:
    """There is already a folder with this name, maybe with a login that works."""
    return (paths.user_home() / "accounts" / name).is_dir()


def discard(name: str) -> None:
    """Forget the login of an account that was not added in the end."""
    folder = (paths.user_home() / "accounts" / name).resolve()
    if folder.parent == (paths.user_home() / "accounts").resolve():
        shutil.rmtree(folder, ignore_errors=True)


def _environment(account: dict) -> dict:
    return proc.clean_env(account.get("env"), drop_store_aliases=registry.get(account["tool"]).get("drop_store_aliases", False))


def _status(account: dict) -> proc.Done | None:
    """What the CLI says about its session. The text may have an address: never print or store it."""
    status, command = registry.get(account["tool"]).get("login_status_args"), registry.find_command(account["tool"], account.get("command"))
    return proc.run([command, *status], cwd=Path.home(), timeout=30, env=_environment(account)) if status and command else None


def signed_in(account: dict) -> bool:
    """True also when the CLI has no way to tell, or did not manage to answer."""
    done = _status(account)
    return done is None or done.code in (0, 124, 127)


def who(account: dict) -> str:
    """The address that is signed in, if the CLI tells. Only for comparing: never print or store it."""
    done = _status(account)
    match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", done.output) if done else None
    return match[0].casefold() if match else ""


def same_login(account: dict, others: dict[str, dict]) -> str | None:
    """Name of another account with the same login. Two of them would share one quota and double nothing."""
    mine = who(account)
    return next((n for n, a in others.items() if mine and a["tool"] == account["tool"] and who(a) == mine), None)


def how_to_install(tool: str) -> str:
    manifest = registry.get(tool)
    return f"Instala {manifest['title']}" + (f": {manifest['install']}" if manifest.get("install") else "")


def command(tool: str, override: str | None = None) -> str:
    found = registry.find_command(tool, override)
    if not found:
        raise ValueError(f"{registry.get(tool)['title']} no está instalado. {how_to_install(tool)}")
    return found


def login(account: dict) -> int:
    """The CLI's own sign-in, in this terminal. Flock never sees the credentials."""
    manifest = registry.get(account["tool"])
    return subprocess.run([command(account["tool"], account.get("command")), *manifest.get("login_args", [])], env=_environment(account)).returncode


def sign_in(account: dict, others: dict[str, dict]) -> str:
    """Open the CLI's sign-in and check how it went. Returns why the account cannot be used like this, or ''."""
    if code := login(account):
        return f"No se completó el inicio de sesión (la CLI terminó con el código {code}): se canceló o caducó la espera."
    if not signed_in(account):
        return "El inicio de sesión terminó, pero la CLI dice que no hay ninguna sesión abierta."
    if twin := same_login(account, others):
        return f"Es la misma cuenta que {twin}: comparten cuota, así que no suma nada."
    return ""


def best_model(tool: str, models: list[str]) -> str:
    """The manifest's suggestion if the account offers it, else the first model it lists."""
    suggested = registry.get(tool).get("suggested_models") or []
    return next((m for m in suggested if not models or m in models), models[0] if models else "")
