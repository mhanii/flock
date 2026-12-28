"""Which files a task may touch, and whether two tasks can run side by side."""
from __future__ import annotations

from functools import lru_cache
import re

# Installing a dependency rewrites these, whatever the task's scope says.
_ALWAYS = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "uv.lock", "poetry.lock", "cargo.lock",
           "go.sum", "composer.lock", "gemfile.lock"}


def normalize(pattern: str) -> str:
    text = pattern.strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.rstrip("/") if text not in ("/", ".") else ""


def is_inside(pattern: str) -> bool:
    return not (".." in re.split(r"[/\\]", pattern) or ":" in pattern or pattern.strip().startswith(("/", "\\", "~")))


@lru_cache(maxsize=1024)
def _regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"(?:/.*)?", re.I)


def allowed(path: str, scope: list[str]) -> bool:
    path = path.replace("\\", "/")
    if not scope or path.rsplit("/", 1)[-1].lower() in _ALWAYS:
        return True
    return any(p == "" or _regex(p).fullmatch(path) for p in map(normalize, scope))


def _may_meet(a: str, b: str) -> bool:
    """Compare the literal text before the first wildcard. When in doubt, say yes."""
    lit_a, lit_b = (re.split(r"[*?]", p, maxsplit=1)[0].lower() for p in (a, b))
    wild_a, wild_b = len(lit_a) < len(a), len(lit_b) < len(b)
    if not wild_a and not wild_b:
        return False  # Two plain paths, and neither contains the other.
    if wild_a and wild_b:
        ext_a, ext_b = (re.search(r"\*(\.\w+)$", p) for p in (a, b))
        if ext_a and ext_b and ext_a[1].lower() != ext_b[1].lower():
            return False
        return lit_a.startswith(lit_b) or lit_b.startswith(lit_a)
    plain, glob = (lit_b, lit_a) if wild_a else (lit_a, lit_b)
    return plain.startswith(glob) or glob.startswith(plain + "/")


def overlap(a: list[str], b: list[str]) -> bool:
    """True if two scopes may touch the same file. An empty scope means the whole repo."""
    if not a or not b:
        return True
    return any(_regex(x).fullmatch(y) or _regex(y).fullmatch(x) or _may_meet(x, y)
               for x in map(normalize, a) for y in map(normalize, b))
