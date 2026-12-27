"""Where the agents are seen: one window per job, divided into one pane per agent.

It only opens and divides the window. What each pane shows is in `view`. The agents do not live here: closing the window, or never
opening it, changes nothing in the work. Windows Terminal on Windows, tmux on Linux.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

from flock.common import io, proc, ui

TEAM, FLOCK = "@equipo", "@flock"  # Lanes that are not a task: the state of the whole, and who plans, directs and reviews.
FIRST_TAB = 3   # Tasks that fit beside those two. The rest go to more tabs.
PER_TAB = 4
_TERMINALS = (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"), ("kitty",), ("alacritty", "-e"), ("xterm", "-e"))


def why_not(config: dict, env: dict | None = None) -> str:
    """'' if a window can be opened here, or the reason."""
    env = os.environ if env is None else env
    if env.get("FLOCK_NO_GUI") or not config["view"]["window"]:
        return "está apagada"
    if env.get("CI"):
        return "esto es una integración continua"
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return "" if env.get("TMUX") else "es una conexión remota"
    if proc.WINDOWS:
        return "" if shutil.which("wt") else "falta Windows Terminal: winget install Microsoft.WindowsTerminal"
    if not proc.which("tmux"):
        return "falta tmux"
    return ""


def divide(lanes: list[str], opened: int = 0) -> list[tuple]:
    """How to divide the window for these lanes, as steps that any terminal can follow: ("tab", lane), ("focus", n), which goes to
    the nth pane of its tab by order of creation, and ("right" or "below", lane), which divides the pane that has the focus.
    `opened`: how many tasks were there before."""
    steps: list[tuple] = []
    if TEAM in lanes:
        steps, lanes = [("tab", TEAM), ("right", FLOCK)], [n for n in lanes if n not in (TEAM, FLOCK)]
    elif not opened and lanes:
        first, lanes = lanes[:FIRST_TAB], lanes[FIRST_TAB:]
        # Beside the team: Flock above on the left, and the tasks in reading order.
        steps = {1: [("focus", 1), ("below", 0)],
                 2: [("focus", 1), ("below", 1), ("focus", 1), ("right", 0)],
                 3: [("focus", 1), ("below", 1), ("right", 2), ("focus", 1), ("right", 0)]}[len(first)]
        steps = [(what, first[n]) if what != "focus" else (what, n) for what, n in steps]
    for at in range(0, len(lanes), PER_TAB):
        some = lanes[at:at + PER_TAB]
        steps.append(("tab", some[0]))
        if len(some) > 1:
            steps.append(("right", some[1]))
        if len(some) > 3:
            steps.append(("below", some[3]))
        if len(some) > 2:
            steps += [("focus", 0), ("below", some[2])]
    return steps


def command(run_id: str, lane: str) -> list[str]:
    """What runs in a pane. The terminal may already be open with another environment, so everything goes in the arguments."""
    home = ["--home", os.environ["FLOCK_HOME"]] if os.environ.get("FLOCK_HOME") else []
    return proc.own_command("view", lane, "--run", run_id, *home)


def _name(run_id: str) -> str:
    return f"flock-{run_id}"


def show(root: Path, run_id: str, steps: list[tuple], titles: dict[str, str]) -> None:
    """Follow the steps. Raises OSError or ValueError if the terminal cannot."""
    if steps:
        (_wt if proc.WINDOWS else _tmux)(Path(root), run_id, steps, titles)


# ------------------------------------------------------------------ Windows Terminal
def wt_arguments(root: Path, run_id: str, steps: list[tuple], titles: dict[str, str]) -> list[str]:
    def pane(lane: str) -> list[str]:
        # Without the fixed title the tab would show the path of Python. A semicolon would start another order.
        words = ["--title", io.clip(ui.plain(titles.get(lane, lane)), 200), "--suppressApplicationTitle", "-d", str(root), *command(run_id, lane)]
        return [w.replace(";", "\\;") for w in words]
    new = steps[0] == ("tab", TEAM)
    parts = [] if new else [["focus-tab", "-t", "0"]]
    for what, value in steps:
        if what == "focus":
            parts += [["move-focus", "first"], *[["move-focus", "nextInOrder"]] * value]
        elif what == "tab":
            parts.append(["new-tab", *pane(value)])
        else:
            share = ["--size", "0.66"] if value == FLOCK else []
            parts.append(["split-pane", "--vertical" if what == "right" else "--horizontal", *share, *pane(value)])
    parts += [["focus-tab", "-t", "0"], ["move-focus", "first"]]  # Where the questions are.
    out = ["-w", _name(run_id), *(["--size", "180,46"] if new else [])]
    for n, part in enumerate(parts):
        out += [*([";"] if n else []), *part]
    return out


def _wt(root: Path, run_id: str, steps: list[tuple], titles: dict[str, str]) -> None:
    subprocess.Popen([shutil.which("wt") or "wt", *wt_arguments(root, run_id, steps, titles)], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ tmux
def _run(*args: str, cwd: Path | None = None) -> str:
    # At the end of an argument, a semicolon would start another order.
    args = [a[:-1] + "\\;" if a.endswith(";") else a for a in args]
    done = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=20, cwd=cwd)
    if done.returncode:
        raise ValueError(f"tmux: {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def _tmux(root: Path, run_id: str, steps: list[tuple], titles: dict[str, str]) -> None:
    name, inside = _name(run_id), bool(os.environ.get("TMUX"))
    new = steps[0] == ("tab", TEAM)
    if new and subprocess.run(["tmux", "has-session", "-t", f"={name}"], capture_output=True).returncode == 0:
        _run("kill-session", "-t", f"={name}")
    # tmux names panes %0, %1... as they are created, whatever their place on the screen.
    here = [] if new else sorted(_run("list-panes", "-t", f"{name}:0", "-F", "#{pane_id}").split(), key=lambda p: int(p[1:]))
    now = here[0] if here else ""
    for what, value in steps:
        if what == "focus":
            now = here[value]
            continue
        # Not with -c: tmux runs what a path has between #( and ). Without it, a pane starts where the order was given.
        tail = ["-P", "-F", "#{pane_id}", *command(run_id, value)]
        if what == "tab":
            here = []
            now = _run("new-session", "-d", "-s", name, "-x", "200", "-y", "50", *tail, cwd=root) if new else _run(
                "new-window", "-d", "-t", f"{name}:", *tail, cwd=root)
        else:
            share = ["-l", "66%"] if value == FLOCK else []
            now = _run("split-window", "-d", "-h" if what == "right" else "-v", *share, "-t", now, *tail, cwd=root)
        here.append(now)
        _run("select-pane", "-t", now, "-T", io.clip(ui.plain(titles.get(value, value)), 200).replace("#", "##"))  # A title is a format too.
    for option in (("pane-border-status", "top"), ("pane-border-format", " #{pane_title} ")):
        for window in _run("list-windows", "-t", f"={name}", "-F", "#{window_id}").split():
            _run("set-option", "-w", "-t", window, *option)
    if not new:
        return
    _run("set-option", "-t", name, "mouse", "on")
    if inside:
        _run("switch-client", "-t", name)
        return
    terminal = next((t for t in _TERMINALS if shutil.which(t[0])), None) if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY") else None
    if terminal is None:
        raise ValueError(f"míralo con: tmux attach -t {name}")
    subprocess.Popen([*terminal, "tmux", "attach", "-t", name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
