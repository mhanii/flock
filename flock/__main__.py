"""Runs Flock. By its path too: `python -I flock/__main__.py`, which does not look for modules in the current folder."""
import os
import sys

_home = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _home not in sys.path:
    sys.path.insert(0, _home)

from flock.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
