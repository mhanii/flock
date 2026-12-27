"""A short map of the repo: paths and main symbols, with the files that matter to the task first."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re

from flock.common import git
from flock.verify import scope as scopes

_SKIP_DIRS = {"node_modules", "__pycache__", ".venv", "venv", "dist", "build", "coverage", ".next", "target", "vendor"}
_SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg", ".pdf", ".zip", ".gz", ".whl", ".so", ".dll",
             ".exe", ".db", ".sqlite", ".woff", ".woff2", ".ttf", ".mp3", ".mp4", ".lock", ".map"}
_TS = re.compile(r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:class|function|interface|type|const|enum)\s+([\w$]+)", re.M)
_ROUTE = re.compile(r"""(?:app|router|server|fastify)\.(get|post|put|patch|delete)\s*\(\s*['"]([^'"]+)['"]""", re.I)
_GENERIC = {
    ".go": re.compile(r"^(?:func\s+(?:\([^)]*\)\s*)?([A-Z]\w*)|type\s+([A-Z]\w*))", re.M),
    ".rs": re.compile(r"^\s*pub\s+(?:async\s+)?(?:fn|struct|enum|trait)\s+(\w+)", re.M),
    ".java": re.compile(r"^\s*public\s+(?:[\w<>\[\]]+\s+)*(?:class|interface|record|enum)\s+(\w+)", re.M),
    ".sql": re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.\"`]+)", re.I),
}


def _python(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return re.findall(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)", text, re.M)
    out = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and not n.name.startswith("_")][:6]
            out.append(f"class {node.name}" + (f"[{', '.join(methods)}]" if methods else ""))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            out.append(f"{node.name}({', '.join(a.arg for a in node.args.args[:5])})")
    return out


def _symbols(path: Path) -> list[str]:
    ext = path.suffix.lower()
    try:
        if path.stat().st_size > 256_000:
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if ext == ".py":
        found = _python(text)
    elif ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        found = _TS.findall(text) + [f"{m.upper()} {p}" for m, p in _ROUTE.findall(text)]
    elif path.name == "package.json":
        try:
            found = [f"scripts: {', '.join(json.loads(text).get('scripts', {}))}"]
        except (ValueError, AttributeError):
            found = []
    elif ext in _GENERIC:
        found = [m if isinstance(m, str) else next(filter(None, m), "") for m in _GENERIC[ext].findall(text)]
    else:
        found = []
    return list(dict.fromkeys(f for f in found if f))[:12]


def files(root: Path) -> list[str]:
    listed = git.run(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", check=False).stdout
    # Text and not Path: with thousands of files it is most of the time of a prompt.
    return sorted({f for f in listed.split("\0") if f and _SKIP_DIRS.isdisjoint(f.split("/")[:-1])
                   and os.path.splitext(f)[1].lower() not in _SKIP_EXT and os.path.isfile(os.path.join(root, f))})


def build(root: Path, *, scope: list[str] | None = None, max_chars: int = 6000) -> str:
    """Symbols for files in scope (or for all, without a scope). The rest are listed by path only."""
    names = files(root)
    if not names:
        return "(empty repo)"
    near = [n for n in names if not scope or scopes.allowed(n, scope)]
    first = set(near)
    far = [n for n in names if n not in first]
    lines, size, shown = [], 0, 0
    for name in [*near, *far]:
        found = _symbols(Path(root) / name) if name in first or len(names) <= 40 else []
        line = f"- {name}" + (f": {'; '.join(found)}" if found else "")
        if size + len(line) + 1 > max_chars:
            break
        lines.append(line)
        size += len(line) + 1
        shown += 1
    if shown < len(names):
        lines.append(f"(+{len(names) - shown} more files, use search)")
    return "\n".join(lines)
