"""Taste Skill, whole and as its author wrote it: finished compositions, fitted type and licensed photographs.

It is too big for this repository, so it is downloaded once at a fixed version. It proposes how a page is composed; the director
decides what the page says. Everything here is optional: without it, or if a step fails, the work goes on with the rest of the pack."""
from __future__ import annotations

from functools import lru_cache
import io as streams
import json
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
from urllib.request import urlopen

from flock.common import io, paths, proc

import design_recipes
import install as browser
import skills

COMMIT = "bada7b70eb0c0f0d59ebfeac5c3022d54646b0eb"
DIGEST = "a5355633a6947a011520afa57c40f04926dfb5a3b04e4979e8890415af01d674"
ARCHIVE = f"https://codeload.github.com/Leonxlnx/taste-skill/tar.gz/{COMMIT}"
FORMATS = ("site", "product", "portfolio", "place", "software", "dashboard")
START = f"{paths.STATE_DIR}/design/start"
PLACEHOLDER = {"title": "Un titular que cuenta la idea", "brand": "Marca", "lang": "es", "context": "Una frase que explica qué es y para quién.",
               "menu": ["Uno", "Otro"], "action": "Acción principal"}


def folder() -> Path:
    return paths.user_home() / "taste" / COMMIT[:12]


def ready() -> bool:
    return (folder() / "scripts" / "style.mjs").is_file()


def install() -> bool:
    """Download the fixed version and keep it only if every file is the expected one."""
    if ready():
        return True
    print("Descargando Taste Skill (unos 100 MB, una sola vez)...", flush=True)
    try:
        with urlopen(ARCHIVE, timeout=300) as answer:
            data = answer.read()
    except OSError as exc:
        print(f"No se ha podido descargar Taste Skill: {exc}")
        return False
    folder().parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder().parent, ignore_cleanup_errors=True) as scratch:
        base = Path(scratch) / "taste"
        with tarfile.open(fileobj=streams.BytesIO(data), mode="r:gz") as archive:
            for item in archive:
                parts = Path(item.name).parts[1:]
                inside = parts[2:] if parts[:2] == ("skills", "taste-skill") else parts if parts == ("LICENSE",) else ()
                if item.isfile() and inside and ".." not in inside:
                    target = base.joinpath(*inside)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.extractfile(item).read())
        if skills.digest(base) != DIGEST:
            print("Taste Skill no coincide con la versión revisada. No se instala.")
            return False
        base.replace(folder())
    return True


def _chromium() -> str:
    """The browser this pack already uses, so that its pictures do not depend on what else is installed."""
    modules = browser.node_home() / "node_modules"
    done = proc.run(["node", "-p", "require('playwright').chromium.executablePath()"], cwd=paths.user_home(), timeout=20, env=browser.node_env(modules))
    return done.output.strip() if done.code == 0 else ""


def _style(cwd: Path, *args: str, timeout: float = 90) -> str | None:
    """Run its selector. The seed keeps it from using or writing its own history: ours already avoids repeats."""
    env = proc.clean_env({"TASTE_SKILL_RECENT": "off", "TASTE_SKILL_TMP": str(paths.user_home() / "taste" / "tmp")})
    if {"--words", "--sheet"} & set(args) and (chrome := _chromium()):
        env["CHROME_PATH"] = chrome
    done = proc.run(["node", str(folder() / "scripts" / "style.mjs"), *args], cwd=cwd, timeout=timeout, env=env)
    return done.output if done.code == 0 else None


@lru_cache
def options(kind: str) -> list[dict]:
    """Every composition of a format: id and hint."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        text = _style(Path(scratch), kind, "a page", "--all", "--json", "--seed", "1") if ready() else None
    found = io.find_json_object(text) if text else None
    return (found or {}).get("options", [])


def ids(*kinds: str) -> set[str]:
    return {o["id"] for kind in kinds or FORMATS for o in options(kind)}


def public(kind: str) -> tuple[str, ...]:
    """The formats that share their compositions with this one: screens where people work have their own."""
    return (kind,) if kind == "dashboard" else FORMATS[:-1]


def propose(goal: str, out: Path) -> tuple[list[str], list[Path]]:
    """Lines and contact sheets for the director: what fits the brief, already composed with words in place, on desktop and phone."""
    if not ready():
        return [], []
    facts = " ".join(sorted(design_recipes.tokens(goal) - design_recipes.STOPWORDS))[:400]
    lines, sheets, seed = [], [], str(len(goal) * 7919 % 100000)
    for kind, count in (("site", 9), ("dashboard", 8)):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
            work = Path(scratch)
            dealt = io.find_json_object(_style(work, kind, facts, "--json", "--seed", seed, *(["--all"] if kind == "dashboard" else [])) or "")
            chosen = [o["id"] for o in (dealt or {}).get("options", [])][:count]
            (work / "words.json").write_text(json.dumps(PLACEHOLDER, ensure_ascii=False), encoding="utf-8")
            _style(work, kind, facts, "--from", ",".join(chosen), "--count", str(min(8, len(chosen))), "--start", "--type", "--words", "words.json",
                   "--sheet", "--seed", seed) if chosen else None
            picture = work / ".taste-skill" / "start" / "sheet" / "sheet.jpg"
            if picture.is_file():
                out.mkdir(parents=True, exist_ok=True)
                sheets.append(Path(shutil.copyfile(picture, out / f"compositions-{kind}.jpg")))
        lines.append(f"{'Tools and dashboards' if kind == 'dashboard' else 'Public pages'}: "
                     + "; ".join(f"{o['id']} ({o['hint']})" for o in options(kind)))
    return lines, sheets


def start(workspace: Path, design: str) -> bool:
    """Leave the composition that DESIGN.md names, fitted to its real words, where the author of the page will build on it."""
    chosen, kind = skills.header(design, "Composition"), skills.header(design, "Format")
    if not ready() or not chosen or kind not in FORMATS:
        return False
    if chosen not in ids(kind) and chosen in ids("site"):
        kind = "site"  # The one that has them all.
    if (workspace / START / "GUIDE.txt").is_file():
        return True  # The author may already be working on it.
    opening = re.search(r"(?m)^Opening: (\{.*\})$", design)
    words = {k: v for k, v in (json.loads(opening.group(1)) if opening else PLACEHOLDER).items() if v}
    facts = re.search(r"(?m)^Facts: (.+)$", design)
    font = re.search(r"(?m)^- Font pairing: `([^`]+)`", design)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        work = Path(scratch)
        (work / "words.json").write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
        base = [kind, facts.group(1) if facts else "a page", "--from", chosen, "--start", "--story", "--seed", "7"]
        fitted = [*base, "--type", "--words", "words.json"]  # Twice: on a busy computer the browser may not answer in time.
        guide = _style(work, *fitted) or _style(work, *fitted) or _style(work, *base, "--type") or _style(work, *base)
        made = work / ".taste-skill"
        # The folder is the id, or the id and where the title goes: spectrum-low-left.
        source, story = (next((d for d in sorted((made / part).glob(f"{chosen}*")) if d.name == chosen or d.name.startswith(chosen + "-")), None)
                         for part in ("start", "story"))
        if not guide or not source:
            print(f"Taste could not compose '{chosen}'; the page is composed from DESIGN.md alone", file=sys.stderr)
            return False
        target = workspace / START
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(source, target)
        if story:
            shutil.copytree(story, target / "story")
        # Its paths are those of its own folder; here everything is together.
        guide = re.sub(rf"\.taste-skill/(start|story)/{re.escape(chosen)}[\w-]*/", lambda m: "story/" if m[1] == "story" else "", guide)
        face = (target / "font.css").read_text(encoding="utf-8") if (target / "font.css").is_file() else ""
        if font and face and font.group(1).lower() not in face.lower():
            guide += f"\nDESIGN.md asks for {font.group(1)}: use it, and adjust size, width and line breaks of the title, which were fitted for the font in font.css.\n"
        (target / "GUIDE.txt").write_text(guide, encoding="utf-8")
    return True


def lend(workspace: Path) -> bool:
    """Its texts go to the worktree; its tools run from where they are."""
    if not ready():
        return False
    target = workspace / skills.LENT / "taste"
    for file in (folder() / "SKILL.md", *sorted((folder() / "references").glob("*.md")), *sorted((folder() / "subskills").rglob("*.md"))):
        copy = target / file.relative_to(folder())
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, copy)
    return True
