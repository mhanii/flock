"""Run a task's verify commands and its dependency setup, on the host or in a throwaway container."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
import uuid

from flock.common import gate, io, proc
from flock.verify import compact

_SHELLS = {"sh", "bash", "zsh", "cmd", "cmd.exe", "powershell", "pwsh"}
_META = re.compile(r"[|&;<>`$(){}\n]")
_JOINS = re.compile(r"\|\|?|&&?|;|\d?(?:>>?|<)(?:&\d)?")
_BUILTINS = {"cd", "export", "set", "source", ".", "unset", "alias", "pushd", "popd"}
_MANIFESTS = ("package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "requirements.txt",
              "pyproject.toml", "uv.lock")


def normalize(argv: list[str]) -> list[str]:
    """Reduce 'sh -c "npm test"' to its argv. Raises ValueError if the command really needs a shell."""
    argv = [a for a in argv if a != ""]
    if not argv:
        raise ValueError("comando vacío")
    if len(argv) == 1 and " " in argv[0]:
        argv = _split(argv[0])
    name = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower() if argv else ""
    if name in _SHELLS and len(argv) >= 3 and argv[1].lower() in ("-c", "-lc", "/c", "-command"):
        argv = _split(" ".join(argv[2:]))
    elif name in _SHELLS and len(argv) > 1 and argv[1].startswith(("-", "/")):
        raise ValueError(f"'{' '.join(argv)}' necesita un shell: usa un script del proyecto o varios comandos")
    if not argv:  # It was only blanks.
        raise ValueError("comando vacío")
    if (first := argv[0].lower()) in _BUILTINS or re.match(r"[a-z_]\w*=", first):
        raise ValueError(f"'{shlex.join(argv)}': no hay shell y cada comando empieza en la raíz del proyecto. "
                         "Usa la opción del programa (npm --prefix web test) o un script del proyecto")
    if any(_JOINS.fullmatch(a) for a in argv):  # A program would get them as one more argument.
        raise ValueError(f"'{' '.join(argv)}' necesita un shell: usa un script del proyecto o varios comandos")
    return argv


def _split(text: str) -> list[str]:
    if _META.search(text):
        raise ValueError(f"'{text}' necesita un shell: usa un script del proyecto o varios comandos")
    return shlex.split(text)


def missing(argv: list[str]) -> str:
    """The program that this computer does not have, or ''. One with a path may come with the work."""
    name = argv[0]
    return "" if re.search(r"[\\/]", name) or proc.which(_fallback([name], proc.clean_env())[0]) or name in ("python", "python3") else name


def _fallback(argv: list[str], env: dict) -> list[str]:
    """'pytest -q' works even if only the module is installed."""
    path = next((v for k, v in env.items() if k.upper() == "PATH"), None)
    if argv[0] in ("pytest", "ruff", "mypy", "unittest") and not shutil.which(argv[0], path=path):
        return ["python", "-m", *argv]
    return argv


def _docker(argv: list[str], cwd: Path, image: str, timeout: float, network: bool) -> proc.Done:
    """One container per command, no Docker socket, only the worktree mounted."""
    name = f"flock-{uuid.uuid4().hex[:12]}"
    user = [] if os.name == "nt" else ["--user", f"{os.getuid()}:{os.getgid()}"]
    done = proc.run(["docker", "run", "--rm", "--init", "--name", name, *user, "--pids-limit", "512",
                     "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
                     *([] if network else ["--network", "none"]),
                     "-e", "HOME=/tmp", "-v", f"{Path(cwd).resolve()}:/workspace", "-w", "/workspace", image, *argv],
                    cwd=cwd, timeout=timeout)
    if done.timed_out:
        subprocess.run(["docker", "kill", name], capture_output=True)
    return done


def execute(argv: list[str], cwd: Path, settings: dict, *, network: bool = False) -> proc.Done:
    timeout = float(settings.get("timeout_s", 300))
    if settings.get("runner") == "docker":
        if not settings.get("image"):
            return proc.Done(2, "verify.runner = docker necesita verify.image", False, 0.0)
        return _docker(argv, cwd, settings["image"], timeout, network)
    env = proc.clean_env({"CI": "1"})
    return proc.run(_fallback(argv, env), cwd=cwd, timeout=timeout, env=env)


def verify(commands: list[list[str]], cwd: Path, settings: dict, logs: Path, *, limits: dict,
           name: str = "verify") -> dict:
    """Run every command in order and stop at the first failure."""
    start = time.monotonic()
    if not commands:
        return gate.result(name, "SKIPPED", skip_reason="la tarea no declara comandos")
    for raw in commands:
        try:
            argv = normalize(raw)
        except ValueError as exc:
            return gate.result(name, "FAIL", str(exc), issues=[gate.issue("verify.shell", str(exc))])
        done = execute(argv, cwd, settings)
        log = logs / f"{int(time.time() * 1000)}_{name}_{io.slugify(argv[0], 16)}.log"
        io.atomic_write_text(log, f"$ {shlex.join(argv)}\n{done.output}\n[exit {done.code}]\n")
        if done.code:
            text = compact.compact(done.output, max_lines=limits["log_lines"], max_chars=limits["log_chars"])
            return gate.result(name, "FAIL", f"$ {shlex.join(argv)}\nExit code {done.code}\n{text}"[:4000],
                               log_path=str(log), duration_s=time.monotonic() - start,
                               issues=[gate.issue("verify.exit", f"`{shlex.join(argv)}` terminó con código {done.code}")])
    return gate.result(name, "PASS", f"{len(commands)} comando(s) correctos", duration_s=time.monotonic() - start)


def _install_command(cwd: Path) -> list[str] | None:
    manifest = io.read_json(cwd / "package.json")
    if not isinstance(manifest, dict) or not (manifest.get("dependencies") or manifest.get("devDependencies")):
        return None
    if (cwd / "pnpm-lock.yaml").is_file():
        return ["pnpm", "install", "--frozen-lockfile"]
    if (cwd / "yarn.lock").is_file():
        return ["yarn", "install", "--frozen-lockfile"]
    if (cwd / "package-lock.json").is_file():
        return ["npm", "ci", "--no-audit", "--no-fund"]
    return ["npm", "install", "--no-audit", "--no-fund"]


def _digest(cwd: Path, commands: list[list[str]]) -> str:
    digest = hashlib.sha1(json.dumps(commands).encode())
    for name in _MANIFESTS:
        if (cwd / name).is_file():
            digest.update((cwd / name).read_bytes())
    return digest.hexdigest()


def setup(cwd: Path, settings: dict, logs: Path) -> str:
    """Install dependencies when their manifests changed since the last time. Returns an error, or ''.

    A fresh worktree has no node_modules, so without this every UI task would spend a turn on it.
    """
    commands = list(settings.get("setup") or [])
    if not commands and (auto := _install_command(cwd)):
        commands = [auto]
    if not commands:
        return ""
    stamp = cwd / ".flock-setup"
    installed = (cwd / "node_modules").is_dir() or not (cwd / "package.json").is_file()
    if installed and stamp.is_file() and stamp.read_text() == _digest(cwd, commands):
        return ""
    for argv in commands:
        done = execute(argv, cwd, settings, network=True)
        io.atomic_write_text(logs / f"{int(time.time() * 1000)}_setup.log", f"$ {shlex.join(argv)}\n{done.output}")
        if done.code:
            return f"$ {shlex.join(argv)}\n" + compact.compact(done.output, max_lines=20, max_chars=1500)
    stamp.write_text(_digest(cwd, commands))  # After installing: npm may have written a lockfile.
    return ""
