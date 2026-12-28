"""Child processes that die with their whole tree, on Windows and POSIX.

On Windows each child joins a Job Object with KILL_ON_JOB_CLOSE, so a crash of the supervisor also
ends its agents. On POSIX each child leads its own process group. Agent CLIs start their commands in other
groups, so each child also carries a mark in its environment, which its descendants inherit. Linux shows it in
/proc. On macOS `ps` shows it, but not for Apple's own binaries, so there we also note the descendants now and then.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from flock.common import paths

WINDOWS = os.name == "nt"

# Variables that would make a child believe it is part of the session that launched Flock.
_SESSION_VARS = {
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "AI_AGENT", "CODEX_THREAD_ID", "ANTIGRAVITY_AGENT",
    "GROK_AGENT", "AGENT_ALIAS", "TMUX", "TMUX_PANE", "CODEX_WINDOWS_REGISTERED_CORE",
}
# How some people sign in to Claude Code. An account with its own folder must not inherit another login.
_SIGN_IN = {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"}
_KEYS = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}  # Nor pay with a key that is not its own.
_MARK = "FLOCK_CHILD"
_PROC = Path("/proc")
_WATCH_S = 3.0
_marks: dict[int, str] = {}  # Of each child that is running.
_seen: dict[str, dict[int, int]] = {}  # {mark: {pid: when it began}}, where there is no /proc.
_ROW = re.compile(r"\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+\w{3}\s+(\w{3}\s+\d+\s+[\d:]{8}\s+\d{4})\s*(.*)", re.S)  # Of `ps`.
FLOOD = 200_000_000  # Bytes. A command that writes more than this is in a loop, and would fill the disk before its time is up.
_SESSION_PREFIXES = ("CLAUDE_CODE_", "CURSOR_AGENT", "FLOCK_TASK")


def _is_wsl() -> bool:
    return sys.platform == "linux" and "microsoft" in os.uname().release.lower()


def usable_path(path: str) -> str:
    """WSL adds the Windows PATH, and a Windows npm or python cannot work on Linux files."""
    if not _is_wsl():
        return path
    return os.pathsep.join(p for p in path.split(os.pathsep) if not re.match(r"/mnt/[a-z](/|$)", p))


def which(name: str, path: str | None = None) -> str | None:
    return shutil.which(name, path=usable_path(path if path is not None else os.environ.get("PATH", "")))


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
            env = dict(os.environ if env is None else env)
            # After those of the commands it is part of: a check that starts a server is stopped with everything it started.
            env[_MARK] = ".".join(filter(None, (env.get(_MARK) or os.environ.get(_MARK), self._mark.partition("=")[2])))
        self.popen = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=stdin, stdout=stdout,
                                      stderr=stderr, **options)
        self._look_at = 0.0
        if not WINDOWS:
            _marks[self.pid] = self._mark
        if WINDOWS:
            self._job = _new_job()
            if self._job and not _k32.AssignProcessToJobObject(self._job, int(self.popen._handle)):
                _k32.CloseHandle(self._job)
                self._job = None

    @property
    def pid(self) -> int:
        return self.popen.pid

    def watch(self, now: bool = False) -> None:
        """Call it often while the command runs. Where there is no /proc, it notes what the command has started, before it is orphaned."""
        if not WINDOWS and (now or time.monotonic() >= self._look_at) and not _has_proc():
            _follow(self._mark, self.pid if self.popen.returncode is None else None)
            self._look_at = time.monotonic() + _WATCH_S

    def kill(self) -> None:
        self.watch(now=True)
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
            self.watch(now=True)
            kill_group(self.pid, grace=0.2)
            kill_marked(self._mark)
            if _marks.get(self.pid) == self._mark:
                del _marks[self.pid]


def _has_proc() -> bool:
    return (_PROC / "self" / "environ").exists()


def _marked(mark: str) -> list[int]:
    if not _has_proc():
        return list(_follow(mark))
    found, name = [], mark.partition("=")[2].encode()
    for path in _PROC.glob("[0-9]*/environ"):
        try:
            if any(e.startswith(f"{_MARK}=".encode()) and name in e.partition(b"=")[2].split(b".") for e in path.read_bytes().split(b"\0")):
                found.append(int(path.parent.name))
        except OSError:
            continue  # It has ended, or it is somebody else's.
    return found


def _notes(mark: str) -> Path:
    return paths.user_home() / "running" / f"{mark.partition('=')[2]}.json"


def _follow(mark: str, pid: int | None = None) -> dict[int, int]:
    """What a child has running, without /proc: it (`pid`), what carries its mark, what we saw before and what any of them started.

    It stays in a file, so that another supervisor can end it if this one dies."""
    if mark not in _seen:
        try:
            _seen[mark] = {int(k): int(v) for k, v in json.loads(_notes(mark).read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, AttributeError):
            _seen[mark] = {}
    table, name, before = _table(), mark.partition("=")[2], _seen[mark]
    if not table:
        return {}  # It could not be known now. What we saw is kept.
    ours = {p: row[2] for p, row in table.items() if p == pid or name in row[3] and row[1] == os.getuid()
            and any(name in found.split(".") for found in re.findall(rf"\b{_MARK}=([\w.]+)", row[3]))}
    _seen[mark] = now = _with_descendants(_same(before, table) | ours, table)
    if now.keys() != before.keys():
        try:
            _notes(mark).parent.mkdir(parents=True, exist_ok=True)
            part = _notes(mark).with_suffix(".tmp")
            part.write_text(json.dumps(now), encoding="utf-8")
            part.replace(_notes(mark))
        except OSError:
            pass  # A full disk. It is still in memory.
    return now


def _forget(mark: str) -> None:
    if _seen.pop(mark, None) is not None:
        try:
            _notes(mark).unlink(missing_ok=True)
        except OSError:
            pass


def mark_of(pid: int) -> str:
    """The mark of a child of this process, to find later what it leaves behind."""
    return _marks.get(pid, "")


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def mark_all(name: str | None = None) -> str:
    """Put a mark on everything that this process starts from now on, and return it. With "", no more."""
    before, _, last = os.environ.get(_MARK, "").rpartition(".")
    mine = re.fullmatch(r"s[0-9a-f]{16}", last)
    if name == "":
        if mine:
            os.environ[_MARK] = before
        return ""
    if not mine:
        os.environ[_MARK] = ".".join(filter(None, (before, last, "s" + secrets.token_hex(8))))
    return f"{_MARK}={os.environ[_MARK].rpartition('.')[2]}"


def kill_marked(mark: str, grace: float = 0.5) -> None:
    for sig, wait in ((signal.SIGTERM, grace), (getattr(signal, "SIGKILL", signal.SIGTERM), 1.0)):
        deadline, told = time.monotonic() + wait, set()
        while left := set(_marked(mark)):
            for pid in left - told:
                _signal(pid, sig)
            told |= left
            if time.monotonic() > deadline:
                break
            time.sleep(0.05)
    _forget(mark)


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


def _table() -> dict[int, tuple[int, int, int, str]]:
    """{pid: (parent, user, when it began, command and environment)} of what is running, for where there is no /proc.

    Apple shows the environment of our own processes, except those of its protected binaries (/bin/sleep, for example)."""
    try:
        rows = subprocess.run(["ps", "axeww" if sys.platform == "linux" else "-axEww", "-o", "pid=,ppid=,uid=,stat=,lstart=,command="], capture_output=True,
                              timeout=10, env={**os.environ, "LC_ALL": "C", "TZ": "UTC"}).stdout.decode("utf-8", errors="replace").split("\n")
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for row in map(_ROW.match, rows):
        if row and not row[4].startswith("Z"):  # It has ended, and only waits to be collected.
            out[int(row[1])] = (int(row[2]), int(row[3]), calendar.timegm(time.strptime(row[5], "%b %d %H:%M:%S %Y")), row[6])
    return out


def _same(known: dict[int, int], table: dict) -> dict[int, int]:
    """Those that go on. The system gives the number of one that ended to another, which began later. Linux rounds the hour, so it may change by one."""
    return {pid: born for pid, born in known.items() if pid in table and abs(table[pid][2] - born) <= 1}


def _with_descendants(known: dict[int, int], table: dict) -> dict[int, int]:
    found = dict(known)
    while more := {pid: row[2] for pid, row in table.items() if row[0] in found and pid not in found}:
        found |= more
    return found


def kill_tree(popen: subprocess.Popen) -> None:
    """End a command that shares our process group, and what it started."""
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(popen.pid)], capture_output=True)
    else:
        table = _table()
        family = _with_descendants({popen.pid: table[popen.pid][2]}, table) if popen.pid in table else {}
        family.pop(popen.pid, None)
        popen.terminate()  # First alone and politely: Git removes its locks.
        try:
            popen.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if family := _same(family, _table()) if family else {}:
                for pid in family:
                    _signal(pid, sig)
                time.sleep(0.3)
    if popen.poll() is None:
        popen.kill()
    popen.wait(timeout=10)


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


class Stopped(Exception):
    """The work of this thread is no longer wanted, or will be done again later."""


def run(argv: list[str], *, cwd: Path, timeout: float, env: dict | None = None, stop: threading.Event | None = None) -> Done:
    """Run to completion with stdout and stderr merged. Never uses a shell. Raises Stopped, with nothing left alive, if `stop` is set."""
    start = time.monotonic()
    env = env if env is not None else clean_env()
    # A file instead of a pipe: a grandchild that keeps the pipe open cannot hang us.
    with tempfile.TemporaryFile() as sink:
        try:
            child = Child(resolve(argv, env, cwd), cwd=cwd, env=env, stdout=sink, stderr=subprocess.STDOUT)
        except OSError as exc:
            return Done(127, f"{argv[0]}: {exc}", False, time.monotonic() - start)
        timed_out = flood = False
        try:
            while True:
                child.watch()
                try:
                    code = child.popen.wait(timeout=max(0, min(0.5, start + timeout - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if stop is not None and stop.is_set():
                        child.kill()
                        raise Stopped from None
                    timed_out, flood = time.monotonic() - start >= timeout, os.fstat(sink.fileno()).st_size > FLOOD
                if timed_out or flood:
                    code = 124 if timed_out else 1
                    child.kill()
                    break
        finally:
            child.close()
        flood = flood or os.fstat(sink.fileno()).st_size > FLOOD
        sink.seek(0)
        text = sink.read(1_000_000 if flood else -1).decode("utf-8", errors="replace")
    if flood:
        code = code or 1
        text += f"\nSTOPPED: it wrote more than {FLOOD // 1_000_000} MB of output. This is only the beginning"
    if timed_out:
        text += f"\nTIMEOUT after {timeout:g}s"
    return Done(code, text, timed_out, time.monotonic() - start)
