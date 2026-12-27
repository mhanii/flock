"""Runs Flock from a plain copy of this folder. It has no dependencies, so nothing needs to be installed."""
import os
import sys

_home = os.path.dirname(os.path.abspath(__file__))
if _home not in sys.path:  # With `python -I`, as the installed command does, nobody else adds it.
    sys.path.insert(0, _home)

from flock.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
