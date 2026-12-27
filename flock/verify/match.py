"""Look for the patterns of the learned rules. A program of its own, because a regular expression written by a model can take
forever and Python cannot interrupt one: whoever starts it can. Reads the JSON file it is given and prints what it finds."""
from fnmatch import fnmatch
import json
import re
import sys

LONGEST = 2000  # Of a line. Longer ones are generated files.


def main() -> int:
    with open(sys.argv[1], encoding="utf-8") as file:
        data = json.load(file)
    found = []
    for n, check in enumerate(data["checks"]):
        try:
            pattern = re.compile(check["pattern"])
        except re.error as exc:
            print(f"{check['pattern']}: {exc}")
            return 1
        globs = [g.strip() for g in check["files"].split(",") if g.strip()] or ["*"]
        for name, line, text in data["lines"]:
            if len(text) <= LONGEST and any(fnmatch(name, g) or fnmatch(name.rsplit("/", 1)[-1], g) for g in globs) and pattern.search(text):
                found.append([n, name, line])
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
