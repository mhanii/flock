"""The same tests as `python -m unittest discover -s tests -t .`, one at a time in each of several processes.

  python -m tests.parallel [-j 4] [tests.test_core tests.test_team.Mail ...]

Most of the time they wait for real processes. Each one has its own folders, so they do not get in each other's way.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing
import os
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
_tests: dict[str, unittest.TestCase] = {}


def collect(names: list[str]) -> dict[str, unittest.TestCase]:
    """By id. A module that does not import is a test that fails, as in unittest."""
    loader = unittest.TestLoader()
    suites, found = [loader.loadTestsFromNames(names) if names else loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))], {}
    while suites:
        item = suites.pop()
        if isinstance(item, unittest.TestSuite):
            suites += reversed(list(item))
        else:
            found[item.id()] = item
    return found


def _start(names: list[str]) -> None:
    _tests.update(collect(names))


def _run(name: str) -> tuple[str, float, list[tuple[str, str]], list[str]]:
    """(name, seconds, [(what went wrong, details)], [why it was skipped])"""
    result, start = unittest.TestResult(), time.monotonic()
    unittest.TestSuite([_tests[name]]).run(result)  # The suite also does setUpClass and tearDownClass.
    bad = [("ERROR", text) for _, text in result.errors] + [("FAIL", text) for _, text in result.failures]
    bad += [("UNEXPECTED SUCCESS", "") for _ in result.unexpectedSuccesses]
    if not (result.testsRun or bad or result.skipped):
        bad.append(("ERROR", "It did not run"))
    return name, time.monotonic() - start, bad, [why for _, why in result.skipped]


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m tests.parallel")
    p.add_argument("-j", type=int, default=min(os.cpu_count() or 2, 8), help="how many processes")
    p.add_argument("--slowest", type=int, default=0, metavar="N", help="show the N slowest")
    p.add_argument("names", nargs="*", help="modules, classes or tests. All by default")
    a = p.parse_args()
    start, names = time.monotonic(), list(collect(a.names))
    times, failed, skipped = [], 0, 0
    # spawn: the same on every system, and nothing is inherited from this process.
    with ProcessPoolExecutor(a.j, multiprocessing.get_context("spawn"), _start, (a.names,)) as pool:
        try:
            for done in as_completed([pool.submit(_run, name) for name in names]):
                name, seconds, bad, why = done.result()
                times.append((seconds, name))
                failed, skipped = failed + bool(bad), skipped + bool(why)
                for what, text in bad:
                    print(f"\n{'=' * 70}\n{what}: {name}\n{text}", flush=True)
                if not bad:
                    print("s" if why else ".", end="", flush=True)
        except BaseException:  # Ctrl+C, or a process that died: do not go on with the rest.
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    print(f"\n{'-' * 70}\nRan {len(times)} tests in {time.monotonic() - start:.1f}s with {a.j} processes: {failed} failed, {skipped} skipped")
    for seconds, name in sorted(times, reverse=True)[:a.slowest]:
        print(f"{seconds:7.2f}s  {name}")
    return 1 if failed or not names else 0


if __name__ == "__main__":
    sys.exit(main())
