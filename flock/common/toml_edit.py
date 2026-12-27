"""Writes TOML, which the standard library only reads. A file that already exists is edited in place: what a person
wrote in it, with its comments, order and format, stays; only the text of what changed is touched."""
from __future__ import annotations

from datetime import date, time
import json
import re
import tomllib
from typing import NamedTuple

_BARE = re.compile(r"^[A-Za-z0-9_-]+$")
_STRING = re.compile(r'''"""(?:[^\\]|\\.)*?""""{0,2}|\'\'\'.*?\'\'\''{0,2}|"(?:[^"\\\n]|\\.)*"|'[^'\n]*\'''', re.S)
_PART = r'''(?:"(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[A-Za-z0-9_-]+)'''
_NAME = rf"{_PART}(?:[ \t]*\.[ \t]*{_PART})*"
_HEADER = re.compile(rf"[ \t]*(\[\[?)[ \t]*({_NAME})[ \t]*\]\]?")
_PAIR = re.compile(rf"[ \t]*({_NAME})[ \t]*=[ \t]*")
_SCALAR = re.compile(r"[^,\]}#\r\n]*[^,\]}#\s]")
_REST = re.compile(r"[^\n]*\n?")  # Of a line, after its value: spaces and a comment.
_SPACE = re.compile(r"(?:\s|#[^\n]*)*")
_ABOVE = re.compile(r"(?:[ \t]*#[^\n]*\n)+\Z")
_ITEM = re.compile(r"[ \t]*(,?)([ \t]*(?:#[^\n]*)?\r?\n)")


# ------------------------------------------------------------------ a whole file
def _quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def _key(name: str) -> str:
    return name if _BARE.match(name) else _quoted(name)


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return _quoted(v)
    if isinstance(v, (date, time)):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(_value(i) for i in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(i)}" for k, i in v.items()) + " }"
    raise TypeError(f"No se puede escribir {type(v).__name__} en TOML")


def dumps(data: dict, prefix: str = "") -> str:
    lines, tables = [], []
    for key, value in data.items():
        if value is None:
            continue
        name = f"{prefix}.{_key(key)}" if prefix else _key(key)
        if isinstance(value, dict) and key != "env":
            tables.append(f"\n[{name}]\n{dumps(value, name)}" if any(
                not isinstance(v, dict) for v in value.values()) or not value else dumps(value, name))
        elif _tables(value):
            tables += [f"\n[[{name}]]\n{dumps(i, name)}" for i in value]
        else:
            lines.append(f"{_key(key)} = {_value(value)}")
    return "\n".join([*lines, *(t.rstrip("\n") for t in tables)]) + "\n"


def _tables(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(i, dict) for i in value)


def same(a, b) -> bool:
    """Equal also in type: for Python, 1, 1.0 and True are the same. The order of the keys does not count."""
    return a is b or _plain(a) == _plain(b)


def _plain(value) -> str:
    return json.dumps(value, sort_keys=True, default=lambda v: {type(v).__name__: str(v)})


# ------------------------------------------------------------------ a file that exists
class _Line(NamedTuple):
    """A header or a pair, from the start of its first line to the end of its last one."""
    path: tuple  # With the position in each array of tables: ("accounts", "a", "windows", 0, "name").
    section: tuple | None  # The path of the header it is under. None: it is a header.
    start: int
    value: int
    stop: int  # Where the value ends.
    end: int


def edit(text: str, data: dict) -> str | None:
    """The text with as few changes as possible for it to say `data`. None if that was not possible."""
    try:
        for _ in range(2000):  # One change each time, and the text is read again: no position is ever out of date.
            now = tomllib.loads(text)
            if same(now, data):
                return text
            after = _step(text, data, *_change(now, data))
            if after == text:
                return None
            text = after
    except (ValueError, TypeError, LookupError, AttributeError):  # Whoever calls has another way to save.
        pass
    return None


def _change(old, new, path: tuple = ()) -> tuple[str, tuple]:
    """The first difference: what to do, and where."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            if key not in new:
                return "remove", (*path, key)
        for key in new:
            if key not in old:
                return "add", (*path, key)
            if not same(old[key], new[key]):
                return _change(old[key], new[key], (*path, key))
    if _tables(old) and _tables(new):
        at = next((i for i, (a, b) in enumerate(zip(old, new)) if not same(a, b)), min(len(old), len(new)))
        if len(new) < len(old):
            return "remove", (*path, at)
        return ("add", (*path, at)) if at == len(old) else _change(old[at], new[at], (*path, at))
    return "replace", path


def _step(text: str, data: dict, what: str, path: tuple) -> str:
    lines = _read(text)
    owner = next((x for x in lines if x.section is not None and x.path == path[:len(x.path)]), None)
    if owner and (what == "replace" or owner.path != path):  # Its own pair, or an inline table or array that has it inside.
        return _replace(text, owner, _at(data, owner.path))
    if what == "add":
        return _add(text, lines, path, _at(data, path))
    return _remove(text, [x for x in lines if x.path[:len(path)] == path])


def _at(data, path: tuple):
    for part in path:
        data = data[part]
    return data


def _read(text: str) -> list[_Line]:
    out: list[_Line] = []
    section, arrays, i = (), {}, 0
    while (i := _SPACE.match(text, i).end()) < len(text):
        start = text.rfind("\n", 0, i) + 1
        if head := _HEADER.match(text, start):
            *parents, last = _names(head[2])
            section = ()
            for name in parents:
                section += (name,)
                if section in arrays:
                    section += (arrays[section],)
            section += (last,)
            if head[1] == "[[":
                arrays[section] = arrays.get(section, -1) + 1
                section += (arrays[section],)
            i = _REST.match(text, head.end()).end()
            out.append(_Line(section, None, start, start, start, i))
        else:
            pair = _PAIR.match(text, start)
            stop = _end(text, pair.end())
            i = _REST.match(text, stop).end()
            out.append(_Line(section + _names(pair[1]), section, start, pair.end(), stop, i))
    return out


def _names(key: str) -> tuple[str, ...]:
    out, found = (), tomllib.loads(f"{key} = 0")
    while isinstance(found, dict):
        [(name, found)] = found.items()
        out += (name,)
    return out


def _end(text: str, i: int) -> int:
    """Where the value that starts at `i` ends."""
    if text[i] not in "[{\"'":
        return _SCALAR.match(text, i).end()
    depth = 0
    while True:
        if string := _STRING.match(text, i):
            i = string.end()
        elif text[i] == "#":
            i = _SPACE.match(text, i).end()
        else:
            depth += (text[i] in "[{") - (text[i] in "]}")
            i += 1
        if not depth:
            return i


def _newline(text: str) -> str:
    return "\r\n" if text.partition("\n")[0].endswith("\r") else "\n"


def _replace(text: str, line: _Line, value) -> str:
    old, notes = text[line.value:line.stop], ""
    new = _array(old, value, _newline(text)) if old[0] == "[" and isinstance(value, list) else None
    if new is None:  # The comments that were inside go above the key.
        new = _value(value)
        indent = re.match(r"[ \t]*", text[line.start:])[0]
        notes = "".join(indent + m[0].rstrip() + _newline(text) for m in re.finditer(rf"{_STRING.pattern}|#[^\n]*", old, re.S) if m[0][0] == "#")
    return text[:line.start] + notes + text[line.start:line.value] + new + text[line.stop:]


def _array(old: str, new: list, newline: str) -> str | None:
    """An array with one item per line keeps the lines of the items that stay. None if it is not written like that."""
    if not (head := re.match(r"\[[ \t]*(?:#[^\n]*)?\r?\n", old)):
        return None
    items, start = [], head.end()
    while old[i := _SPACE.match(old, start).end()] != "]":
        if old[i] == "," or not (rest := _ITEM.match(old, stop := _end(old, i))):
            return None
        items.append((tomllib.loads(f"x = {old[i:stop]}")["x"], old[start:i], old[i:stop], rest[1], rest[2]))
        start = rest.end()
    indent = items[0][1].rpartition("\n")[2] if items else "    "
    out = head[0]
    for n, value in enumerate(new, 1):
        if (at := next((k for k, item in enumerate(items) if same(item[0], value)), None)) is None:
            out += f"{indent}{_value(value)},{newline}"
        else:
            _, above, item, comma, rest = items.pop(at)
            out += above + item + (comma if n == len(new) else ",") + rest
    return out + "".join(above[:above.rfind("\n") + 1] for _, above, *_ in items) + old[start:]


def _remove(text: str, gone: list[_Line]) -> str:
    """Only the lines of those keys. A comment on a line of its own stays: it can be about more than the key below."""
    ranges: list[list[int]] = []
    for line in gone:
        if ranges and ranges[-1][1] == line.start:
            ranges[-1][1] = line.end
        else:
            ranges.append([line.start, line.end])
    for start, end in reversed(ranges):
        # Of the empty lines before and after, one is enough. If not, adding and removing would make the file grow.
        if (blank := re.search(r"(?<=\n)[ \t\r]*\n\Z", text[:start])) and re.match(r"[ \t\r]*(?:\n|\Z)", text[end:]):
            start = blank.start()
        text = text[:start] + text[end:]
    return text


def _add(text: str, lines: list[_Line], path: tuple, value) -> str:
    table, key, newline = path[:-1], path[-1], _newline(text)
    name = ".".join(_key(p) for p in table if isinstance(p, str))
    if isinstance(key, int):  # One more in an array of tables.
        return _insert(text, _section_end(text, lines, table), f"\n[[{name}]]\n{dumps(value, name)}", newline)
    pairs = [x for x in lines if x.section == table]
    own = next((x for x in lines if x.section is None and x.path == table), None)
    if table and not own:
        # Made by keys with dots: TOML does not let it have a header too.
        dotted = [x for x in lines if x.section is not None and x.path[:len(table)] == table and len(x.section) < len(table)]
        if dotted:
            return _insert_pair(text, dotted[-1], ".".join(map(_key, path[len(dotted[-1].section):])), value, newline)
    new = dumps({key: value}, name)
    if new.lstrip("\n")[:1] == "[" or table and not own:
        return _insert(text, _section_end(text, lines, table), new if new[0] == "\n" else f"\n[{name}]\n{new}", newline)
    if pairs or own:
        return _insert_pair(text, pairs[-1] if pairs else own, _key(key), value, newline)
    if not lines:
        return _insert(text, len(text), new, newline)
    # The first pair outside of a table: above the first one, and above the comment that this has.
    top = text[:lines[0].start]
    at = above.start() if (above := _ABOVE.search(top)) else len(top)
    if at == 0 and above and top.startswith("# Configuración de Flock"):
        at = top.index("\n") + 1
    return _insert(text, at, new, newline)


def _section_end(text: str, lines: list[_Line], table: tuple) -> int:
    """After everything in that table, with the comments that follow it and are not those of the next header."""
    last = max((n for n, x in enumerate(lines) if x.path[:len(table)] == table), default=-1)
    start = lines[last].end if lines else 0
    between = text[start:lines[last + 1].start] if last + 1 < len(lines) else text[start:]
    if last + 1 < len(lines):
        between = _ABOVE.sub("", between)
    return start + len(re.sub(r"(?:(?<=\n)|\A)\s+\Z", "", between))


def _insert_pair(text: str, after: _Line, key: str, value, newline: str) -> str:
    indent = re.match(r"[ \t]*", text[after.start:])[0]
    glue = "" if text[after.end - 1] == "\n" else newline
    return f"{text[:after.end]}{glue}{indent}{key} = {_value(value)}{newline}{text[after.end:]}"


def _insert(text: str, at: int, new: str, newline: str) -> str:
    """With an empty line between it and what follows."""
    before, after = text[:at], text[at:]
    if before and before[-1] != "\n":
        before += newline
    if after and not re.match(r"[ \t\r]*(?:\n|\Z)", after):
        new += "\n"
    return before + (new if before else new.lstrip("\n")).replace("\n", newline) + after
