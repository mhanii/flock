"""Validator for the JSON Schema subset used in schemas/. Keeps the core free of dependencies."""
from __future__ import annotations

import copy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from flock.common import io, paths

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
}


def _is_type(value, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def errors(value, schema: dict, where: str = "$") -> list[str]:
    out: list[str] = []
    if "const" in schema and value != schema["const"]:
        return [f"{where}: debe ser {schema['const']!r}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{where}: {value!r} no está entre {schema['enum']}"]
    kinds = schema.get("type")
    if kinds:
        kinds = [kinds] if isinstance(kinds, str) else kinds
        if not any(_is_type(value, k) for k in kinds):
            return [f"{where}: se esperaba {'/'.join(kinds)}"]
    if isinstance(value, dict):
        props = schema.get("properties", {})
        out += [f"{where}: falta '{key}'" for key in schema.get("required", []) if key not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                out += errors(item, props[key], f"{where}.{key}")
            elif extra is False:
                out.append(f"{where}: clave desconocida '{key}'")
            elif isinstance(extra, dict):
                out += errors(item, extra, f"{where}.{key}")
    elif isinstance(value, list):
        if len(value) > schema.get("maxItems", len(value)):
            out.append(f"{where}: demasiados elementos (máximo {schema['maxItems']})")
        if len(value) < schema.get("minItems", 0):
            out.append(f"{where}: faltan elementos (mínimo {schema['minItems']})")
        if "items" in schema:
            for idx, item in enumerate(value):
                out += errors(item, schema["items"], f"{where}[{idx}]")
    elif isinstance(value, str):
        if len(value) > schema.get("maxLength", len(value)):
            out.append(f"{where}: texto demasiado largo (máximo {schema['maxLength']})")
        if len(value) < schema.get("minLength", 0):
            out.append(f"{where}: texto demasiado corto")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{where}: no cumple el patrón {schema['pattern']}")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if value < schema.get("minimum", value):
            out.append(f"{where}: mínimo {schema['minimum']}")
        if value > schema.get("maximum", value):
            out.append(f"{where}: máximo {schema['maximum']}")
    return out


@lru_cache(maxsize=None)
def load(name: str) -> dict:
    return json.loads(paths.schema_path(name).read_text(encoding="utf-8"))


def adapted(name: str, folder: Path, kinds: list[str], most: int = 0) -> str:
    """The plan or size schema with this project's kinds of work, and room for `most` tasks. With the usual ones, the bundled one."""
    data = copy.deepcopy(load(name))
    tasks = data["properties"].get("tasks")
    kind = (tasks["items"] if tasks else data)["properties"]["kind"]
    kind["enum"] = [k for k in kind["enum"] if k in kinds] + [k for k in kinds if k not in kind["enum"]]
    if tasks:
        tasks["maxItems"] = max(tasks["maxItems"], most)
    if data == load(name):
        return name
    text = json.dumps(data, ensure_ascii=False)
    file = Path(folder) / f"{name}-{hashlib.sha1(text.encode()).hexdigest()[:10]}.json"  # Never the same name with other contents: it is cached.
    if not file.is_file():
        file.parent.mkdir(parents=True, exist_ok=True)
        io.atomic_write_text(file, text)
    return str(file)


def check(value, name: str) -> list[str]:
    """Validate against schemas/<name>.v1.json. An empty list means valid."""
    return errors(value, load(name))


_COMMA = re.compile(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', re.S)


def _objects(text: str) -> list[dict]:
    """The outermost objects in a text, in order. Models leave real line breaks inside their strings, so those are accepted."""
    decoder, found, idx = json.JSONDecoder(strict=False), [], text.find("{")
    while idx != -1:
        try:
            data, end = decoder.raw_decode(text, idx)
        except (ValueError, RecursionError):
            end = idx + 1
        else:
            found.append(data)
        idx = text.find("{", end)
    return found


def pick(texts: list[str], name: str) -> dict | None:
    """The answer that was asked for, among everything that a model wrote. `texts`: its messages, the last one first.
    The last object that is valid. Without one, the last message's most similar, so that whoever reads it can say what is wrong with it."""
    texts = [t for t in texts if t and "{" in t]
    for fixed in (False, True):
        for text in texts:
            found = _objects(_COMMA.sub(lambda m: "" if m[0] == "," else m[0], text) if fixed else text)
            inside = [v for o in found for v in o.values() if isinstance(v, dict)]  # {"result": {the answer}}
            for options in (found, inside):
                if good := next((o for o in reversed(options) if not check(o, name)), None):
                    return good
    fields = load(name)["properties"].keys()
    close = max(reversed(_objects(texts[0])), key=lambda o: len(o.keys() & fields), default={}) if texts else {}
    return close if close.keys() & fields else None
