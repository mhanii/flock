"""Skills by other people, kept word for word in skills/, and the choice of the few that one task needs.

Each subject has one owner, so that two skills never answer the same question: Taste (taste.py) composes the pages that present something,
Impeccable the screens where people work, Emil Kowalski says how things move, GSAP and Three.js how their library is used. Files that overlap or that expect a chat with a person are never lent."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil

from flock.common import io, paths

HOME = Path(__file__).resolve().parent / "skills"
RECIPES = Path(__file__).resolve().parent / "recipes"
LENT = f"{paths.STATE_DIR}/skills"
NOTE = """They come from other authors and were written for a chat with a person. Here Flock does the reviews and the direction is chosen, so skip their setup, questions, menus and subagents, and any step that writes `DESIGN.md` or `PRODUCT.md`. Files they link that are not here were left out on purpose. Each one rules its own subject: `DESIGN.md` the idea, the words, the palette and the motion values; Taste, when it is listed, composition, sizes and spacing; Emil how things move; GSAP and Three.js how they are used. Controls animate only `transform` and `opacity`; the signature may also use `clip-path`, `mask`, blur, shadow or a shader in a bounded area."""

TASTE = ("taste/SKILL.md", "composition, type and finish of the page")
FLOOR = ("impeccable/reference/craft-floor.md", "the floor of quality, and what gives away a template")
OPERATE = ("impeccable/reference/operate.md", "screens where people work")
PERFORMANCE = ("emil/animation-performance/SKILL.md", "when something drops frames")
SHADERS = ("three/threejs-shaders/SKILL.md", "GLSL and TSL")
ANIMATE = ("emil/animate/SKILL.md", "every animation: properties, curve, interruption, exit")
CHOREOGRAPH = ("emil/choreograph/SKILL.md", "several things that move together")


def digest(folder: Path) -> str:
    """One hash for all the files of a source, to prove that nobody edited them."""
    total = hashlib.sha256()
    for file in sorted((f for f in folder.rglob("*") if f.is_file()), key=lambda f: f.relative_to(folder).as_posix()):
        total.update(file.relative_to(folder).as_posix().encode() + b"\0" + hashlib.sha256(file.read_bytes()).digest())
    return total.hexdigest()


def sources() -> dict[str, dict]:
    return json.loads((HOME / "sources.json").read_text(encoding="utf-8"))


def header(design: str, name: str) -> str:
    found = re.search(rf"(?m)^{name}: *(.+)$", design)
    return found.group(1).strip().lower() if found else ""


def uses_react(workspace: Path) -> bool:
    files = [workspace / "package.json", *workspace.glob("*/package.json")]
    return any("react" in ((io.read_json(f, {}) or {}).get("dependencies") or {}) for f in files if f.is_file())


def choose(design: str, workspace: Path, *, composed: bool = False) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(the three at most that lead, those to open when the moment comes). Each entry is a path in the lent folder and what it is for.

    Three, because agents do worse with more guides at once, however good: they follow the wrong one (SkillsBench, arXiv 2602.12670)."""
    dial = re.search(r"motion=(\d+)", header(design, "Dials"))
    moving = int(dial.group(1)) >= 4 if dial else False
    technique = set(re.findall(r"\w+", header(design, "Technique")))
    triggers = re.findall(r"(?m)^- Motion `[\w-]+` \((\w+),", design)
    react = uses_react(workspace)
    many = len(triggers) > 1 or header(design, "Ambition") == "showcase"
    # Who says how it looks: Taste for a page that presents something, Impeccable for a screen where people work.
    # Behind a whole site neither composes: Taste keeps every ground still and Impeccable's operate is for tools.
    living = header(design, "Stage") == "background"
    order = [FLOOR] if living else [TASTE] if composed and header(design, "Format") != "dashboard" else [FLOOR, OPERATE]
    if moving:
        order.append(CHOREOGRAPH if many and len(order) == 1 else ANIMATE)
    if "gsap" in technique:
        order.append(("gsap/gsap-scrolltrigger/SKILL.md", "scroll, pin and scrub") if "scroll" in triggers else ("gsap/gsap-timeline/SKILL.md", "sequences"))
    if "three" in technique:
        order.append(("three/threejs-fundamentals/SKILL.md", "scene, camera, resize, cleanup"))
    if "drag" in triggers:
        order.append(("emil/gestures/SKILL.md", "dragging and swiping"))
    if living:
        order.append(SHADERS if "webgl" in technique else PERFORMANCE)
    lead, later = order[:3], order[3:]
    if moving:
        later += [ANIMATE, CHOREOGRAPH, ("emil/review-animations/STANDARDS.md", "check your motion values before you deliver"),
                  PERFORMANCE, ("emil/interrupt-ui/SKILL.md", "what opens, closes or switches, clicked again halfway")]
    if "gsap" in technique:
        later += [("gsap/gsap-timeline/SKILL.md", "sequences"), ("gsap/gsap-core/SKILL.md", "the API"),
                  ("gsap/gsap-plugins/SKILL.md", "SplitText, Flip, MorphSVG, Draggable, MotionPath"),
                  *([("gsap/gsap-react/SKILL.md", "useGSAP and cleanup")] if react else [])]
    if "three" in technique:
        later += [("three/threejs-materials/SKILL.md", "materials"), ("three/threejs-postprocessing/SKILL.md", "bloom and passes"),
                  ("three/threejs-performance/SKILL.md", "frame cost"),
                  *([("three/threejs-react-three-fiber/SKILL.md", "Three.js in React")] if react else [])]
    if technique & {"three", "webgl"}:
        later.append(SHADERS)
    later += [FLOOR, ("emil/emil-design-eng/SKILL.md", "press, hover, popovers and other details of a component"),
              ("emil/pick-ui-library/SKILL.md", "before you hand-make or install a toast, drawer, menu or combobox"),
              ("impeccable/reference/adapt.md", "phones"), ("impeccable/reference/harden.md", "errors, long texts, edge cases"),
              ("vercel/command.md", "forms, focus, touch and browser details, before you deliver"),
              ("emil/break-ui/SKILL.md", "real data: long names, one item, none"), ("emil/fix-layout-shift/SKILL.md", "content that jumps while it loads"),
              ("impeccable/reference/polish.md", "the last pass, when all the rest is finished")]
    if TASTE not in lead:
        later += [("impeccable/reference/typeset.md", "type"), ("impeccable/reference/layout.md", "spacing and rhythm")]
    return lead, [e for e in dict(later).items() if e not in lead]


def lend(entries: list[tuple[str, str]], recipes: list[str], workspace: Path) -> None:
    """Copy them into the ignored .flock folder of the worktree: any CLI can open files there, and Git never sees them."""
    target = io.own(workspace, LENT)
    shutil.rmtree(target, ignore_errors=True)
    for name, _ in entries:
        source = HOME / name
        if name == TASTE[0]:
            continue  # taste.lend() does it: that one is not in this repository.
        # A skill with its own folder travels with the notes it cites; from Impeccable, only the file.
        for file in sorted(source.parent.glob("*.md")) if name.startswith("emil/") else [source]:
            copy = target / file.relative_to(HOME)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, copy)
    for recipe in recipes:
        (target / "flock").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(RECIPES / f"{recipe}.md", target / "flock" / f"{recipe}.md")


def block(design: str, recipes: list[str], workspace: Path, *, composed: bool = False) -> str:
    """What the task reads about its skills. Their text stays in files, so the prompt only carries where they are and when to open them."""
    lead, later = choose(design, workspace, composed=composed)
    lend(lead + later, recipes, workspace)
    lead = lead + [(f"flock/{r}.md", "written for this kind of interface") for r in recipes]
    text = ""
    if composed:
        import taste
        taste.lend(workspace)
        text = f"""\n\n## Your opening is already composed
`{taste.START}/` holds `opening.html` and `opening.css`, fitted to the words of `DESIGN.md` on desktop and phone, `story/` with the sequence of the rest of the page, and `GUIDE.txt`, which says how to picture it. Read them first and build on them: fill every slot with real material of the subject, never leave a grey box. The deal is done, so do not run `style.mjs` again, nor `gate.mjs` or the old kit.
In its commands, `<skill>` is `{taste.folder().as_posix()}`. `photos.mjs` there finds licensed photographs; `look.mjs` shows the page at five sizes."""

    def listed(entries: list[tuple[str, str]], mark: str) -> str:
        return mark.join(f"`{name}` ({use})" for name, use in entries)
    return (f"{text}\n\n## Skills, in `{LENT}/`\nRead these whole before you write code:\n- {listed(lead, chr(10) + '- ')}\n"
            f"Open only if you need it: {listed(later, ', ')}.\n{NOTE}")
