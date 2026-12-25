"""Search how admired sites move and compose: 800 moves and cards measured by the author of Taste Skill, in their own words."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from math import log
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # The agent runs it from its own folder and shell.

import taste  # noqa: E402

FAMILIES = ("motion", "cards", "heroes")


def library() -> list[dict]:
    folder = taste.folder() / "library"
    if not (folder / "studied-moves.json").is_file():
        return []
    read = lambda name: json.loads((folder / name).read_text(encoding="utf-8"))  # noqa: E731
    found = [{"id": m["id"], "what": m["what"], "how": m["mechanics"], "build": m["rebuild"], "about": f"{m['area']} {m['level']}"}
             for m in read("studied-moves.json")["moves"]]
    for family in FAMILIES:
        found += [{"id": p["id"], "what": p["what"], "how": p.get("motion") or p["blueprint"]["at1440"], "build": f"On phones: {p.get('phone') or p['blueprint'].get('at390', '')}",
                   "about": f"{family} {p['name']} {p.get('trigger', '')}"} for p in read("patterns.json")["families"][family]]
    return found


def _words(text: str) -> list[str]:
    return [w[:-1] if len(w) > 4 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]{3,}", text.lower())]


def search(query: str, limit: int = 8, entries: list[dict] | None = None) -> list[dict]:
    """Rare words count more, and more in what it does than in how it is measured."""
    entries = library() if entries is None else entries
    bags = [Counter(_words(f"{e['id']} {e['about']} {e['what']}") * 2 + _words(f"{e['how']} {e['build']}")) for e in entries]
    seen = Counter(w for bag in bags for w in bag)
    wanted = set(_words(query))
    scores = [(sum(log(1 + len(entries) / seen[w]) * min(bag[w], 3) for w in wanted if bag[w]), n) for n, bag in enumerate(bags)]
    return [entries[n] for score, n in sorted(scores, key=lambda s: (-s[0], s[1]))[:limit] if score]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", help='In English: "text assembles from particles on first pointer move"')
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()
    for e in search(args.query, args.limit):
        print(f"## {e['id']}\n{e['what']}\nMeasured: {e['how'][:420]}\nBuild: {e['build'][:320]}\n")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
