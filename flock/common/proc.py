"""Child processes that die with their whole tree, on Windows and POSIX.

On Windows each child joins a Job Object with KILL_ON_JOB_CLOSE, so a crash of the supervisor also
ends its agents. On POSIX each child leads its own process group. Agent CLIs start their commands in other
groups, so on Linux each child also carries a mark in its environment, which its descendants inherit.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time

WINDOWS = os.name == "nt"
if WINDOWS:  # The programs that are started by their name alone, such as git, are not looked for in the project either.
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

# Variables that would make a child believe it is part of the session that launched Flock.
_SESSION_VARS = {
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "AI_AGENT", "CODEX_THREAD_ID", "ANTIGRAVITY_AGENT",
    "GROK_AGENT", "AGENT_ALIAS", "TMUX", "TMUX_PANE", "CODEX_WINDOWS_REGISTERED_CORE",
}
# How some people sign in to Claude Code. An account with its own folder must not inherit another login.
_SIGN_IN = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"}
_KEYS = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}  # Nor pay with a key that is not its own.
_MARK = "FLOCK_CHILD"
_SESSION_PREFIXES = ("CLAUDE_CODE_", "CURSOR_AGENT", "FLOCK_TASK")


def _is_wsl() -> bool:
    return sys.platform == "linux" and "microsoft" in os.uname().release.lower()


def usable_path(path: str) -> str:
    """WSL adds the Windows PATH, and a Windows npm or python cannot work on Linux files."""
    if not _is_wsl():
        return path
    return os.pathsep.join(p for p in path.split(os.pathsep) if not re.match(r"/mnt/[a-z](/|$)", p))


def which(name: str, path: str | None = None) -> str | None:
    path = usable_path(path if path is not None else os.environ.get("PATH", ""))
    if WINDOWS and not os.path.dirname(name):
        return _in_path(name, path, os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD"))
    return shutil.which(name, path=path)


def _in_path(name: str, path: str, extensions: str) -> str | None:
    """Windows looks first in the current folder, where a project may have its own git.exe or npm.cmd. This only looks in PATH."""
    endings = [e for e in extensions.split(";") if e]
    names = [name] if any(name.lower().endswith(e.lower()) for e in endings) else [name + e for e in endings]
    return next((file for folder in path.split(os.pathsep) if folder.strip('"') for each in names
                 if os.path.isfile(file := os.path.join(folder.strip('"'), each))), None)


def own_command(*args: str) -> list[str]:
    """Flock itself, from any folder. `python -m flock` would import the flock/, json.py... of the project where it runs."""
    return [sys.executable, "-I", "-X", "utf8", str(Path(__file__).resolve().parents[1] / "__main__.py"), *args]


def clean_env(extra: dict | None = None, *, drop_store_aliases: bool = False) -> dict:
    apart = "CLAUDE_CONFIG_DIR" in (extra or {})
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in _SESSION_VARS and not k.upper().startswith(_SESSION_PREFIXES) and not (apart and k.upper() in _KEYS)
           or k.upper() in _SIGN_IN and not apart}
    env["PYTHONUTF8"] = "1"
    if "PATH" in env:
        env["PATH"] = usable_path(env["PATH"])
    if drop_store_aliases and WINDOWS:
        # Codex's sandbox cannot start the Microsoft Store builds of pwsh or python.
        key = next((k for k in env if k.upper() == "PATH"), "PATH")
        env[key] = os.pathsep.join(p for p in env.get(key, "").split(os.pathsep)
                                   if "windowsapps" not in p.lower())
    for key, value in (extra or {}).items():
        env[key] = os.path.expandvars(os.path.expanduser(str(value)))
    return env


if WINDOWS:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]

    class _Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class _Extended(ctypes.Structure):
        _fields_ = [("Basic", _Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    def _new_job():
        job = _k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            _k32.CloseHandle(job)
            return None
        return job


class Child:
    """A running command. kill() ends every descendant."""

    def __init__(self, argv: list[str], *, cwd: Path, env: dict | None = None, stdin=subprocess.DEVNULL,
                 stdout=subprocess.PIPE, stderr=subprocess.PIPE):
        self._job = None
        options: dict = {}
        if WINDOWS:
            options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            options["start_new_session"] = True
            self._mark = f"{_MARK}={secrets.token_hex(8)}"
            env = {**(os.environ if env is None else env), _MARK: self._mark.partition("=")[2]}
        self.popen = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=stdin, stdout=stdout,
                                      stderr=stderr, **options)
        if WINDOWS:
            self._job = _new_job()
            if self._job and not _k32.AssignProcessToJobObject(self._job, int(self.popen._handle)):
                _k32.CloseHandle(self._job)
                self._job = None

    @property
    def pid(self) -> int:
        return self.popen.pid

    def kill(self) -> None:
        if WINDOWS:
            if self._job:
                _k32.TerminateJobObject(self._job, 1)
            else:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pid)], capture_output=True)
        else:
            kill_group(self.pid)
            kill_marked(self._mark)
        try:
            self.popen.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.popen.kill()

    def close(self) -> None:
        """Release the job. Anything the command left running in the background ends here."""
        if self._job:
            _k32.CloseHandle(self._job)
            self._job = None
        elif not WINDOWS:
            kill_group(self.pid, grace=0.2)
            kill_marked(self._mark)


def _marked(mark: str) -> list[int]:
    """Linux only: elsewhere there is no /proc."""
    found = []
    for path in Path("/proc").glob("[0-9]*/environ"):
        try:
            if mark.encode() in path.read_bytes().split(b"\0"):
                found.append(int(path.parent.name))
        except OSError:
            continue  # It has ended, or it is somebody else's.
    return found


def mark_of(pid: int) -> str:
    """The mark of a child, to find later what it leaves behind. Empty where there is no /proc."""
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return ""
    return next((e.decode() for e in env if e.startswith(f"{_MARK}=".encode())), "")


def kill_marked(mark: str, grace: float = 0.5) -> None:
    for sig, wait in ((signal.SIGTERM, grace), (getattr(signal, "SIGKILL", signal.SIGTERM), 1.0)):
        deadline, told = time.monotonic() + wait, set()
        while left := set(_marked(mark)):
            for pid in left - told:
                try:
                    os.kill(pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
            told |= left
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)


def kill_group(pid: int, grace: float = 2.0) -> None:
    for sig, wait in ((signal.SIGTERM, grace), (getattr(signal, "SIGKILL", signal.SIGTERM), 0)):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            try:
                os.killpg(pid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.05)


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    if WINDOWS:
        handle = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = wintypes.DWORD()
        ok = _k32.GetExitCodeProcess(handle, ctypes.byref(code))
        _k32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


@dataclass(frozen=True)
class Done:
    code: int
    output: str
    timed_out: bool
    duration_s: float


def project_python(cwd: Path, path: str | None = None) -> str:
    """The Python of the project, not the isolated one that runs Flock: its .venv, or the one on PATH."""
    folders, link = [Path(cwd)], Path(cwd) / ".git"
    if link.is_file():  # A worktree: the main checkout may hold the virtual environment.
        target = link.read_text(encoding="utf-8", errors="replace").removeprefix("gitdir:").strip()
        folders += Path(target).parents[2:3]
    for folder in folders:
        for name in (".venv", "venv"):
            exe = folder / name / ("Scripts/python.exe" if WINDOWS else "bin/python")
            if exe.is_file():
                return str(exe)
    own = Path(sys.prefix).resolve()
    for folder in usable_path(path or os.environ.get("PATH", "")).split(os.pathsep):
        if not folder or "windowsapps" in folder.lower():
            continue  # The Store alias only opens the Store.
        for name in ("python3", "python"):
            found = shutil.which(name, path=folder)
            if found and (sys.prefix == sys.base_prefix or own not in Path(found).absolute().parents):
                return found
    return sys.executable


def resolve(argv: list[str], env: dict | None = None, cwd: Path = Path(".")) -> list[str]:
    """Find npm.cmd and friends on Windows, where CreateProcess only looks for .exe."""
    if not argv:
        raise ValueError("Empty command")
    path = next((v for k, v in (env or os.environ).items() if k.upper() == "PATH"), None)
    name = argv[0]
    if name in ("python", "python3"):
        return [project_python(cwd, path), *argv[1:]]
    return [which(name, path) or name, *argv[1:]]


def run(argv: list[str], *, cwd: Path, timeout: float, env: dict | None = None) -> Done:
    """Run to completion with stdout and stderr merged. Never uses a shell."""
    start = time.monotonic()
    env = env if env is not None else clean_env()
    # A file instead of a pipe: a grandchild that keeps the pipe open cannot hang us.
    with tempfile.TemporaryFile() as sink:
        try:
            child = Child(resolve(argv, env, cwd), cwd=cwd, env=env, stdout=sink, stderr=subprocess.STDOUT)
        except OSError as exc:
            return Done(127, f"{argv[0]}: {exc}", False, time.monotonic() - start)
        timed_out = False
        try:
            code = child.popen.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out, code = True, 124
            child.kill()
        finally:
            child.close()
        sink.seek(0)
        text = sink.read().decode("utf-8", errors="replace")
    if timed_out:
        text += f"\nTIMEOUT after {timeout:g}s"
    return Done(code, text, timed_out, time.monotonic() - start)
