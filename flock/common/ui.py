"""Terminal output and menus with arrow keys. Without a terminal, menus fall back to numbered input."""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
import shutil
import sys
import time

_CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33", "blue": "34", "cyan": "36", "reverse": "7"}
_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_][^\x1b]*\x1b\\|[@-Z\\-_])?")
_COLORS = re.compile(r"\x1b\[[\d;]*m")
_CODE = r"(?:[0-47]|22|39|[39][1-6])"
_READABLE = re.compile(rf"\x1b\[(?:{_CODE}(?:;{_CODE})*)?m")  # Not the ones that hide text: concealed, black, backgrounds.


class _Clean:
    """The way of everything that is printed to the terminal: whatever a text brings, only colours get through."""

    def __init__(self, stream):
        self.raw = stream

    def write(self, text: str) -> int:
        self.raw.write(plain(text, keep_color=True))
        return len(text)

    def writelines(self, lines) -> None:
        for line in lines:
            self.write(line)

    def __getattr__(self, name: str):
        return getattr(self.raw, name)


def draw(text: str) -> None:
    """Print what moves the cursor. Only for what Flock draws: any other text in it must have gone through `plain`."""
    stream = sys.stdout.raw if isinstance(sys.stdout, _Clean) else sys.stdout
    stream.write(text)
    stream.flush()


def setup() -> None:
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if os.name == "nt" and sys.stdout.isatty():
        os.system("")  # Turns on ANSI sequences in the classic console.
    for name in ("stdout", "stderr"):
        if not isinstance(getattr(sys, name), (_Clean, type(None))):
            setattr(sys, name, _Clean(getattr(sys, name)))


def _color() -> bool:
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"


def paint(text: str, *styles: str) -> str:
    return f"\x1b[{';'.join(_CODES[s] for s in styles)}m{text}\x1b[0m" if _color() and styles else text


def plain(text: str, *, keep_color: bool = False) -> str:
    """Text of an agent, safe to print: a terminal obeys the control characters that it receives, wherever they come from."""
    text = str(text or "")
    if text.isprintable():
        return text
    text = _ESCAPES.sub(lambda m: m[0] if keep_color and _READABLE.fullmatch(m[0]) else "", text.replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(line if line.isprintable() else "".join(map(_visible, line)) for line in text.expandtabs(4).split("\n"))


def _visible(c: str) -> str:
    # The two joiners are part of emoji and of some languages. The marks that change the direction of a line are not printable.
    return c if c.isprintable() or c in "\x1b\u200c\u200d" else " " if c.isspace() else ""


def wrap(line: str, width: int) -> list[str]:
    """Break a line that may have colours at the spaces. They go on in the next one."""
    out = []
    for part in line.split("\n"):
        row, size, color = "", 0, ""
        for word in re.findall(r"\x1b\[[\d;]*m|\s+|[^\s\x1b]+", part):
            if _COLORS.fullmatch(word):
                color, row = "" if word == "\x1b[0m" else color + word, row + word
                continue
            while size + len(word) > width:
                if size and not word.isspace() and len(word) <= width:
                    head, word = "", word
                else:
                    head, word = word[:width - size], "" if word.isspace() else word[width - size:]
                out.append(row + head + ("\x1b[0m" if color else ""))
                row, size = color, 0
            row, size = row + word, size + len(word)
        out.append(row)
    return out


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
@contextmanager
def _keys():
    """Receive each key as it is pressed, for as long as a menu is open. Nothing typed ahead is lost."""
    if os.name == "nt" or not sys.stdin.isatty():
        yield
        return
    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd, termios.TCSADRAIN)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _key() -> str:
    """Read one key: up, down, space, enter, back, or the character itself."""
    if os.name == "nt":
        import msvcrt
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            return {"H": "up", "P": "down", "K": "back", "M": "enter"}.get(msvcrt.getwch(), "")
    else:
        import select
        fd = sys.stdin.fileno()
        ch = os.read(fd, 1).decode(errors="replace")
        if ch == "\x1b":
            rest = os.read(fd, 2).decode(errors="replace") if select.select([fd], [], [], 0.05)[0] else ""
            return {"": "back", "[A": "up", "[B": "down", "[D": "back", "[C": "enter",
                    "OA": "up", "OB": "down", "OD": "back", "OC": "enter"}.get(rest, "")
    if ch == "\x03":
        raise KeyboardInterrupt
    return {"\r": "enter", "\n": "enter", " ": "space", "\x1b": "back", "k": "up", "j": "down", "q": "back"}.get(ch, ch)


keys = _keys


def forget_typed() -> None:
    """Throw away what was typed before a question was on the screen: it cannot be its answer."""
    if os.name == "nt":
        import msvcrt
        while msvcrt.kbhit():
            msvcrt.getwch()
    elif sys.stdin.isatty():
        import termios
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)


class Prompt:
    """A line that the person writes while the screen goes on changing. Use it inside `keys()`."""

    def __init__(self):
        self.text = ""

    def read(self, wait: float) -> str | None:
        """Take what is typed during `wait` seconds. Returns the line when they press enter."""
        deadline = time.monotonic() + wait
        while True:
            got = self._typed(max(0.0, deadline - time.monotonic()))
            # A paste arrives all at once, and its line breaks are part of the message.
            enter = got.endswith(("\r", "\n"))
            for ch in plain_keys(got[:-1] if enter else got):
                self.text = self.text[:-1] if ch in "\x08\x7f" else self.text + ch
            if enter:
                line, self.text = self.text, ""
                return line
            if time.monotonic() >= deadline:
                return None

    @staticmethod
    def _typed(wait: float) -> str:
        if os.name == "nt":
            import msvcrt
            end, out = time.monotonic() + wait, ""
            while not msvcrt.kbhit():
                if time.monotonic() >= end:
                    return ""
                time.sleep(0.02)
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0") and msvcrt.kbhit():
                    msvcrt.getwch()  # An arrow or a function key.
                    continue
                if ch == "\x03":
                    raise KeyboardInterrupt
                out += ch
            return out
        import select
        fd = sys.stdin.fileno()
        if not select.select([fd], [], [], wait)[0]:
            return ""
        data = os.read(fd, 65536)
        if not data:
            raise KeyboardInterrupt  # The terminal has been closed.
        while data[-1] >= 0x80 and select.select([fd], [], [], 0.02)[0]:  # Half a character.
            data += os.read(fd, 4)
        return data.decode("utf-8", errors="replace")


def plain_keys(text: str) -> str:
    return "".join(c for c in _ESCAPES.sub("", text).replace("\r", "\n") if c in "\n\x08\x7f" or c.isprintable())


def _menu(title: str, options: list[tuple[str, str]], **how) -> list[int] | None:
    """Draw a menu, wait for a choice and erase it. Returns the chosen positions, or None to go back."""
    with _keys():
        return _draw(title, options, **how)


_HELP = {"one": "↑↓ mover · intro elegir", "many": "↑↓ mover · espacio marcar · intro continuar",
         "order": "↑↓ mover · espacio añadir o quitar · el número es la prioridad · intro continuar"}


def _draw(title: str, options: list[tuple[str, str]], *, mode: str = "one", chosen: list[int] = (), cursor: int = 0,
          note: list[str] = (), back: bool = False, actions: set[int] = frozenset()) -> list[int] | None:
    """Choosing one of `actions` returns [that position] at once, whatever was marked."""
    chosen, title, note = list(chosen), plain(title, keep_color=True), [plain(line, keep_color=True) for line in note]
    size = shutil.get_terminal_size()
    width, height = max(30, size.columns - 2), max(3, min(len(options), size.lines - len(note) - 5))
    label_width = min(max((len(o[0]) for o in options), default=0), width // 2)
    head = [paint(title[:width], "bold"), *(line[:width] for line in note),
            paint((_HELP[mode] + (" · esc volver" if back else ""))[:width], "dim")]
    drawn = 0
    draw("\x1b[?25l")
    try:
        while True:
            top = max(0, min(cursor - height // 2, len(options) - height))
            lines = list(head)
            for i in range(top, min(top + height, len(options))):
                label, hint = options[i]
                if mode == "one" or i in actions:
                    mark = "" if mode == "one" else "  "
                elif mode == "many":
                    mark = "◉ " if i in chosen else "○ "
                else:
                    mark = f"{chosen.index(i) + 1} " if i in chosen else "· "
                text = f"{'›' if i == cursor else ' '} {mark}{label.ljust(label_width)}"[:width]
                room = max(0, width - len(text) - 2)
                lines.append((paint(text, "cyan") if i == cursor else text) + "  " + paint(hint[:room], "dim"))
            draw((f"\x1b[{drawn}A" if drawn else "") + "".join(f"\r\x1b[K{line}\n" for line in lines))
            drawn = len(lines)
            key = _key()
            if key in ("up", "down"):
                cursor = (cursor + (1 if key == "down" else -1)) % len(options)
            elif key == "back" and back:
                return None
            elif key in ("space", "enter") and cursor in actions:
                return [cursor]
            elif key == "space" and mode != "one":
                chosen.remove(cursor) if cursor in chosen else chosen.append(cursor)
            elif key == "enter":
                return [cursor] if mode == "one" else sorted(chosen) if mode == "many" else chosen
    finally:
        draw((f"\x1b[{drawn}A\r\x1b[J" if drawn else "") + "\x1b[?25h")


def _numbered(title: str, options: list[tuple[str, str]], default: str, note: list[str]) -> str:
    print("\n".join([title, *note]))
    for n, (label, hint) in enumerate(options, 1):
        print(f"  {n}. {label}" + (f"  ({hint})" if hint else ""))
    return ask("Número", default)


def _norm(options) -> list[tuple[str, str]]:
    return [(plain(o), "") if isinstance(o, str) else (plain(o[0]), plain(o[1])) for o in options]


def select(title: str, options: list, default: int = 0, *, note: list[str] = (), back: bool = False, echo: bool = False) -> int | None:
    """Choose one. With back=True, None means the person changed their mind."""
    options = _norm(options)
    if interactive() and _color():
        got = _menu(title, options, cursor=default, note=note, back=back)
        index = got[0] if got else None
    else:
        while True:
            text = _numbered(title + (" (0 = volver)" if back else ""), options, str(default + 1), note)
            if text.isdigit() and (1 if not back else 0) <= int(text) <= len(options):
                index = int(text) - 1 if int(text) else None
                break
    if echo and index is not None:
        print(f"{paint('✓', 'green')} {title} {paint(options[index][0], 'bold')}")
    return index


def multiselect(title: str, options: list, chosen=(), *, order: bool = False, note: list[str] = (), back: bool = False,
                actions: set[int] = frozenset()) -> list[int] | None:
    """Choose several. With order=True the result keeps the order in which they were marked."""
    options = _norm(options)
    if not options:
        return []
    if interactive() and _color():
        return _menu(title, options, mode="order" if order else "many", chosen=chosen if order else sorted(chosen), note=note, back=back,
                     actions=actions)
    how = "varios, por orden y separados por comas" if order else "varios, separados por comas"
    while True:
        text = _numbered(f"{title} ({how}; 0 = ninguno)", options,
                         ",".join(str(i + 1) for i in (chosen if order else sorted(chosen))) or "0", note)
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if all(p.isdigit() and int(p) <= len(options) for p in parts):
            picked = list(dict.fromkeys(int(p) - 1 for p in parts if int(p)))
            return picked if order else sorted(picked)


def ask(text: str, default: str = "") -> str:
    suffix = paint(f" [{default}]", "dim") if default else ""
    return input(f"{plain(text, keep_color=True)}{plain(suffix, keep_color=True)}: ").strip() or default


def confirm(text: str, default: bool = True) -> bool:
    answer = input(f"{plain(text, keep_color=True)} {paint('[S/n]' if default else '[s/N]', 'dim')} ").strip().lower()
    return default if not answer else answer in ("s", "si", "sí", "y", "yes")


def number(text: str, default: float, low: float, high: float) -> float:
    """Ask until the answer is a number in range. Accepts 40, 40% and 40,5."""
    while True:
        try:
            value = float(ask(text, f"{default:g}").rstrip("% ").replace(",", "."))
        except ValueError:
            value = low - 1
        if low <= value <= high:
            return value
        print(paint(f"Escribe un número entre {low:g} y {high:g}.", "yellow"))
