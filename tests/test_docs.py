"""The documentation cannot promise commands, settings or pages that do not exist."""
from __future__ import annotations

from contextlib import redirect_stderr
import io
from pathlib import Path
import re
import shlex
import tomllib
import unittest

from flock.cli import parser
from flock.common import config

ROOT = Path(__file__).resolve().parents[1]
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md")), ROOT / "skills" / "flock" / "SKILL.md"]


def blocks(text: str, *languages: str) -> list[str]:
    return [body for lang, body in re.findall(r"^```(\w*)\n(.*?)^```", text, re.M | re.S) if lang in languages]


def slug(title: str) -> str:
    return re.sub(r"[^\w\- ]", "", title.lower()).strip().replace(" ", "-")


class Docs(unittest.TestCase):
    def test_every_command_is_valid(self):
        checked = 0
        for page in PAGES:
            text = page.read_text(encoding="utf-8")
            lines = [ln for body in blocks(text, "bash") for ln in body.splitlines() if ln.startswith("flk ")]
            inline = [c for c in re.findall(r"`(flk [^`]+)`", re.sub(r"^```.*?^```", "", text, flags=re.M | re.S))]
            for command in [*lines, *inline]:
                words = shlex.split(command, comments=True)[1:]
                error = io.StringIO()
                try:
                    with redirect_stderr(error):
                        parser().parse_args(words)
                except SystemExit:
                    # A bare mention, such as `flk send`, names the command without its arguments.
                    names = next(a.choices for a in parser()._actions if a.dest == "command")
                    if not (len(words) == 1 and words[0] in names):
                        self.fail(f"{page.name}: {command}\n{error.getvalue()}")
                checked += 1
        self.assertGreater(checked, 60)

    def test_nothing_is_left_undocumented(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in PAGES)
        orders = next(a.choices for a in parser()._actions if a.dest == "command")
        self.assertEqual([n for n in orders if not re.search(rf"flk {n}\b", text)], [])
        names = [k for section, values in config.DEFAULTS.items() for k in (values if isinstance(values, dict) and values else [section])]
        self.assertEqual([n for n in names if not re.search(rf"\b{n}\b", text)], [])

    def test_every_setting_is_valid(self):
        for page in PAGES:
            for body in blocks(page.read_text(encoding="utf-8"), "toml"):
                data = tomllib.loads(body)
                self.assertEqual(config.validate(config.merge(config.DEFAULTS, data)), [], page.name)
                for section, value in data.items():
                    self.assertIn(section, config.DEFAULTS, page.name)
                    if section not in ("accounts", "work", "packs", "pricing", "kinds") and isinstance(value, dict):
                        self.assertLessEqual(set(value), set(config.DEFAULTS[section]), f"{page.name}: [{section}]")

    def test_every_link_goes_somewhere(self):
        for page in PAGES:
            text = page.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^)]+)\)", text):
                if target.startswith("http"):
                    continue
                name, _, anchor = target.partition("#")
                file = (page.parent / name).resolve() if name else page
                self.assertTrue(file.exists(), f"{page.name}: {target}")
                if anchor:
                    self.assertIn(anchor, {slug(t) for t in re.findall(r"^#+ (.+)$", file.read_text(encoding="utf-8"), re.M)}, f"{page.name}: {target}")


if __name__ == "__main__":
    unittest.main()
