"""Terminal output and menus with arrow keys. Without a terminal, menus fall back to numbered input."""
from __future__ import annotations

import os
import re
import shutil
import sys

_CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "blue": "34", "cyan": "36"}


def setup() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if os.name == "nt" and sys.stdout.isatty():
        os.system("")  # Turns on ANSI sequences in the classic console.


def _color() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def paint(text: str, *styles: str) -> str:
    return f"\x1b[{';'.join(_CODES[s] for s in styles)}m{text}\x1b[0m" if _color() and styles else text


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def table(rows: list[list[str]], header: list[str]) -> str:
    plain = [[re.sub(r"\x1b\[[\d;]*m", "", str(c)) for c in r] for r in [header, *rows]]
    widths = [max(len(r[i]) for r in plain) for i in range(len(header))]
    lines = []
    for n, row in enumerate([header, *rows]):
        cells = [str(c) + " " * (w - len(p)) for c, p, w in zip(row, plain[n], widths)]
        line = "  ".join(cells).rstrip()
        lines.append(paint(line, "dim") if n == 0 else line)
    return "\n".join(lines)


def bar(used: float, width: int = 16) -> str:
    full = round(width * min(100, max(0, used)) / 100)
    style = "red" if used >= 90 else "yellow" if used >= 70 else "green"
    return paint("█" * full, style) + paint("░" * (width - full), "dim")


# ------------------------------------------------------------------ keys
def _key() -> str:
    """Read one key: up, down, space, enter, or the character itself."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down"}.get(msvcrt.getwch(), "")
    else:
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            ch = os.read(fd, 1).decode(errors="replace")
            if ch == "\x1b":
                import select
                rest = os.read(fd, 2).decode(errors="replace") if select.select([fd], [], [], 0.05)[0] else ""
                return {"[A": "up", "[B": "down"}.get(rest, "")
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
    if ch == "\x03":
        raise KeyboardInterrupt
    return {"\r": "enter", "\n": "enter", " ": "space", "k": "up", "j": "down"}.get(ch, ch)


def _menu(title: str, options: list[tuple[str, str]], chosen: set[int], many: bool, cursor: int) -> set[int]:
    height = max(3, min(len(options), shutil.get_terminal_size().lines - 5))
    width = shutil.get_terminal_size().columns - 2
    print(paint(title, "bold"))
    print(paint("↑↓ mover · espacio marcar · intro continuar" if many else "↑↓ mover · intro elegir", "dim"))
    drawn = 0
    sys.stdout.write("\x1b[?25l")
    try:
        while True:
            top = max(0, min(cursor - height // 2, len(options) - height))
            if drawn:
                sys.stdout.write(f"\x1b[{drawn}A")
            drawn = min(height, len(options))
            for i in range(top, top + drawn):
                label, hint = options[i]
                mark = ("◉ " if i in chosen else "○ ") if many else ""
                text = f"{'›' if i == cursor else ' '} {mark}{label}"
                room = max(0, width - len(text) - 2)
                line = paint(text[:width], "cyan") if i == cursor else text[:width]
                sys.stdout.write(f"\r\x1b[K{line}  {paint(hint[:room], 'dim')}\n")
            sys.stdout.flush()
            key = _key()
            if key in ("up", "down"):
                cursor = (cursor + (1 if key == "down" else -1)) % len(options)
            elif key == "space" and many:
                chosen ^= {cursor}
            elif key == "enter":
                return chosen if many else {cursor}
    finally:
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()


def _numbered(title: str, options: list[tuple[str, str]], default: str) -> str:
    print(title)
    for n, (label, hint) in enumerate(options, 1):
        print(f"  {n}. {label}" + (f"  ({hint})" if hint else ""))
    return ask("Número", default)


def _norm(options) -> list[tuple[str, str]]:
    return [(o, "") if isinstance(o, str) else (o[0], o[1] or "") for o in options]


def select(title: str, options: list, default: int = 0) -> int:
    options = _norm(options)
    if interactive() and _color():
        return _menu(title, options, set(), False, default).pop()
    while True:
        text = _numbered(title, options, str(default + 1))
        if text.isdigit() and 1 <= int(text) <= len(options):
            return int(text) - 1


def multiselect(title: str, options: list, chosen: set[int] = frozenset()) -> list[int]:
    options = _norm(options)
    if not options:
        return []
    if interactive() and _color():
        return sorted(_menu(title, options, set(chosen), True, 0))
    while True:
        text = _numbered(title + " (varios, separados por comas; 0 = ninguno)", options,
                         ",".join(str(i + 1) for i in sorted(chosen)) or "0")
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if all(p.isdigit() and int(p) <= len(options) for p in parts):
            return sorted({int(p) - 1 for p in parts if int(p)})


def ask(text: str, default: str = "") -> str:
    suffix = paint(f" [{default}]", "dim") if default else ""
    return input(f"{text}{suffix}: ").strip() or default


def confirm(text: str, default: bool = True) -> bool:
    answer = input(f"{text} {paint('[S/n]' if default else '[s/N]', 'dim')} ").strip().lower()
    return default if not answer else answer in ("s", "si", "sí", "y", "yes")
