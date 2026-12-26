"""How well a real model tells a small change from a big one. Spends quota, so it is not one of the tests:

    python tests/measure_size.py agy-2/gemini-4-neon-medium
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flock.adapters import invoke  # noqa: E402
from flock.common import config  # noqa: E402
from flock.control import size  # noqa: E402
from flock.verify import context, packs  # noqa: E402

CASES = json.loads((ROOT / "tests" / "size_cases.json").read_text(encoding="utf-8"))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    name, _, model = sys.argv[1].partition("/")
    account = config.load()["accounts"][name]
    optional = {rule: text for _, manifest in packs.available().values() for rule, text in (manifest.get("optional_rules") or {}).items()}
    rules = "\n".join(f"- {rule}: {text}" for rule, text in optional.items())

    def ask(case: dict) -> tuple[str, list[str]]:
        prompt = context.join(size.RUBRIC, f"What can be ignored:\n{rules}\n\nWhat there is now:\n{case['about']}\n\nThe request:\n{case['request']}")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            done = invoke.invoke(account["tool"], invoke.Turn(prompt, Path(folder), model=model, schema="size", permission="read_only", timeout_s=240),
                                 command=account.get("command"), env=account.get("env"))
        said = done.data or {}
        return said.get("size") or f"sin respuesta: {done.error[:80]}", sorted(said.get("ignore") or [])
    with ThreadPoolExecutor(3) as pool:
        answers = list(pool.map(ask, CASES))
    wrong = [(case, answer) for case, answer in zip(CASES, answers) if answer != (case["size"], sorted(case.get("ignore", [])))]
    for case, answer in wrong:
        print(f"{case['request']}\n   esperado {case['size']} {case.get('ignore', [])}, respondió {answer[0]} {answer[1]}")
    print(f"{len(CASES) - len(wrong)} de {len(CASES)} bien")
    return bool(wrong)


if __name__ == "__main__":
    raise SystemExit(main())
