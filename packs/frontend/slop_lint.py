"""Static check for generic AI-looking UI code. P0 fails the gate, P1 is advice."""
from __future__ import annotations

import argparse
import colorsys
import os
from pathlib import Path
import re
import time

from flock.common import gate
from flock.common.io import inside, is_link, read_json

import detector
import palette as colors

GATE = "frontend:slop_lint"
MARKUP = {".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".astro"}
STYLES = {".css", ".scss", ".sass", ".less"}
SCRIPTS = {".js", ".mjs", ".ts"}
SKIP_DIRS = {
    "node_modules", "dist", "build", "out", "vendor", "vendored", "coverage", "artifacts", "__pycache__", "venv",
    "tests", "test", "__tests__", "__mocks__", "e2e", "cypress",
}
SKIP_NAMES = re.compile(r"\.min\.|\.bundle\.|\.d\.ts$|\.(test|spec|stories|config)\.|^(jquery|bootstrap|normalize)\b", re.I)
MAX_BYTES = 800_000

HEX = re.compile(r"#[0-9a-fA-F]{6}\b")
RGB = re.compile(r"rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)(?:\s*[,/]\s*([\d.]+)(%?))?")
TW_STOP = re.compile(r"\b(?:from|via|to)-(purple|indigo|violet|fuchsia|pink|cyan|blue)-[3-9]00\b", re.I)
TW_GRADIENT = re.compile(r"\bbg-(?:gradient|linear|radial|conic)\b", re.I)
CSS_GRADIENT = re.compile(r"(?:linear|radial|conic)-gradient\((?:[^;{}()]|\([^()]*\)){0,400}\)", re.I)
NEON_CYANS = {"#06B6D4", "#22D3EE", "#00FFFF"}
HEADING = re.compile(r"<h[1-3]\b[^>]*>.*?</h[1-3]>|(?<![\w-])h[1-3](?![\w-])[^{};<>]*\{[^}]*\}", re.I | re.S)
GRADIENT_TEXT = re.compile(
    r"bg-clip-text[^>]{0,160}text-transparent|text-transparent[^>]{0,160}bg-clip-text|background-clip\s*:\s*text", re.I)
PLACEHOLDER = re.compile(
    r"\b(?:lorem\s+ipsum|dolor\s+sit\s+amet|test\s+user|john\s+doe|acme\s+corp|texto\s+de\s+ejemplo|usuario\s+de\s+prueba"
    r"|(?:sample\s+)?item\s+1(?!\s*(?:of|de|/|-|:|\d|[.,]\d)))\b", re.I)
DIALOG = re.compile(r"\bwindow\.(alert|confirm|prompt)\s*\(|(?<![\w.$])(alert|confirm|prompt)\s*\((?![^()]*\)\s*\{)")
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2728\u26A1\u2705\u274C\u2B50]")
UI_TEXT = re.compile(r"<(button|a|h[1-4]|nav|summary|span|label)\b[^>]*>([^<]{0,180})</\1>", re.I | re.S)
STOCK_EMOJI = set("\U0001F680\u2728\U0001F525\u26A1\U0001F4A1\U0001F3AF\U0001F389\U0001F916")
RAW_JSON = re.compile(r"<pre[^>]*>\s*(?:<code[^>]*>\s*)?\{?\s*JSON\.stringify\s*\(|(?:dangerouslySetInnerHTML|innerHTML)[^>\n]{0,80}JSON\.stringify", re.I)
TRANSITION_ALL = re.compile(r"(?<![\w-])transition-all\b|(?<![\w-])transition(?:-property)?\s*:\s*all\b", re.I)
_GEOMETRY = r"(?<![\w-])(?:(?:max-|min-)?(?:width|height)|top|left|right|bottom|(?:margin|padding)(?:-\w+)*)(?![\w-])"
GEOMETRY = re.compile(_GEOMETRY, re.I)
TRANSITION_VALUE = re.compile(
    r"(?<![\w-])transition(?:-property)?\s*:\s*(?:\"[^\"\n]*\"|'[^'\n]*'|`[^`\n]*`|[^;}\"'\n]*)|(?<![\w-])transition-\[[^\]]*\]", re.I)
LOOP = re.compile(r"\banimate-(?:bounce|ping)\b")
PULSE = re.compile(r"\banimate-pulse\b")
DEFAULT_CTA = re.compile(r"(?<![\w:-])bg-(?:blue|indigo|purple|violet)-[56]00\b")
CTA_CONTEXT = re.compile(r"<button|<a\b|<Button|btn|\bcta\b|submit", re.I)
BUZZWORD = re.compile(
    r"(?<![\w-])(?:revolutionary|seamless(?:ly)?|supercharge|next-gen|unlock\s+the\s+power|game-changing"
    r"|revolucionari[oa]|sin\s+fisuras|potencia\s+tu)(?![\w-]|\s*=)", re.I)
FONT_FAMILY = re.compile(r"font-family\s*:\s*([^;}\n]+)", re.I)
GENERIC_FONTS = {"arial", "roboto", "helvetica", "helvetica neue", "sans-serif", "system-ui", "-apple-system",
                 "blinkmacsystemfont", "segoe ui"}
INPUT = re.compile(r"<(?:input|Input)\b[^<]{0,600}")  # Up to the next tag: a JSX attribute may hold a ">".
ZOOM = re.compile(r"<meta[^>]*name=[\"']viewport[\"'][^>]*(?:user-scalable\s*=\s*(?:no|0)|maximum-scale\s*=\s*1(?![\d.]))[^>]*>", re.I)
HOVER_SCALE = re.compile(r"(?<![\w-])hover:scale-(?:105|110|125)\b")
SHADOW = re.compile(r"box-shadow\s*:\s*([^;}\n]+)|(?<![\w-])shadow-\[([^\]]+)\]", re.I)
SHADOW_BLUR = re.compile(r"-?[\d.]+(?:px)?\s+-?[\d.]+(?:px)?\s+([\d.]+)px")
MOTION = re.compile(r"@keyframes\b|(?<![\w-])transition\s*:(?!\s*none)|(?<![\w-])(?:transition-(?:all|transform|opacity|colors|shadow)|animate-\w+)\b", re.I)
REDUCED = re.compile(r"prefers-reduced-motion|motion-(?:reduce|safe):|useReducedMotion|reducedMotion", re.I)

_STRING = r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`'
SCRIPT_COMMENT = re.compile(rf"({_STRING})|/\*.*?\*/|(?<![:\w/])//[^\n]*", re.S)
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _blank(match: re.Match) -> str:
    if match.re is SCRIPT_COMMENT and match.group(1):
        return match.group(0)
    return re.sub(r"[^\n]", " ", match.group(0))


def strip_comments(text: str, suffix: str) -> str:
    """Replace comments with spaces, so offsets and line numbers stay the same."""
    if suffix in STYLES:
        text = CSS_COMMENT.sub(_blank, text)
        return re.sub(r"(?m)(?<![:\w/(\"'])//[^\n]*", _blank, text) if suffix != ".css" else text
    if suffix in {".html", ".htm", ".vue", ".svelte", ".astro"}:
        text = HTML_COMMENT.sub(_blank, text)
        text = re.sub(r"(<style\b[^>]*>)(.*?)(?=</style>)",
                      lambda m: m.group(1) + CSS_COMMENT.sub(_blank, m.group(2)), text, flags=re.S | re.I)
        return re.sub(r"(<script\b[^>]*>)(.*?)(?=</script>)",
                      lambda m: m.group(1) + SCRIPT_COMMENT.sub(_blank, m.group(2)), text, flags=re.S | re.I)
    return SCRIPT_COMMENT.sub(_blank, text)


def ui_files(workspace: Path) -> list[Path]:
    found = []
    for folder, dirs, names in os.walk(workspace):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith("."))
        found += [Path(folder) / n for n in sorted(names)]
    return [p for p in found if p.suffix.lower() in MARKUP | STYLES | SCRIPTS and not SKIP_NAMES.search(p.name)
            and (not is_link(p) or inside(workspace, p))]


def changed_files(workspace: Path, names: list[str]) -> list[Path]:
    out = []
    for name in names:
        rel = Path(name)
        if (any(p.lower() in SKIP_DIRS or p.startswith(".") for p in rel.parts[:-1]) or SKIP_NAMES.search(rel.name)
                or rel.suffix.lower() not in MARKUP | STYLES | SCRIPTS):
            continue
        if (workspace / rel).is_file() and inside(workspace, workspace / rel):
            out.append(workspace / rel)
    return out


def _read(path: Path) -> str | None:
    """The code without comments, or None if the file is generated or has no UI."""
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if max(map(len, text.splitlines()), default=0) > 4000 and path.suffix.lower() not in MARKUP:
        return None  # Minified.
    if path.suffix.lower() in SCRIPTS and not re.search(r"document\.|innerHTML|className|<[a-z][\w-]*[\s>]|\bwindow\.", text):
        return None  # Server or build code.
    return strip_comments(text, path.suffix.lower())


def _colors_in(text: str) -> list[tuple[str, float]]:
    """Every hex or rgb color with its opacity."""
    out = [(h.upper(), 1.0) for h in HEX.findall(text)]
    for r, g, b, alpha, percent in RGB.findall(text):
        value = float(alpha) / (100 if percent else 1) if alpha else 1.0
        out.append((colors.to_hex((int(r), int(g), int(b))), value))
    return out


def _is_neon(color: str, alpha: float) -> bool:
    _, light, sat = colorsys.rgb_to_hls(*(v / 255 for v in colors.rgb(color)))
    return alpha >= 0.15 and (colors.is_ai_hue(color) or color in NEON_CYANS or (sat > 0.9 and light > 0.4 and alpha >= 0.4))


def scan(path: Path, rel: str, text: str, allowed: set[str]) -> list[dict]:
    """Issues of one file. `allowed` holds the colors that DESIGN.md itself uses."""
    issues, suffix = [], path.suffix.lower()
    lines = text.split("\n")
    has_copy = suffix not in STYLES

    def add(rule: str, severity: str, offset: int, message: str, fix: str) -> None:
        issues.append(gate.issue(rule, message, severity=severity, file=rel, line=text.count("\n", 0, offset) + 1, fix_hint=fix))

    offset, pulses = 0, []
    for index, line in enumerate(lines):
        stops = {m.lower() for m in TW_STOP.findall(line)}
        if stops & {"purple", "indigo", "violet", "fuchsia"} and (len(stops) > 1 or TW_GRADIENT.search(line)) or {"cyan", "blue"} <= stops:
            add("ai-purple-gradient", "P0", offset, f"Gradient with {', '.join(sorted(stops))}",
                "Use a solid DESIGN.md surface or accent.")
        match = next((m for m in TRANSITION_VALUE.finditer(line) if GEOMETRY.search(m.group(0))), None)
        if match:
            add("layout-prop-transition", "P1", offset, f"Animates layout: {match.group(0)[:70]}", "Animate transform, opacity or clip-path.")
        if TRANSITION_ALL.search(line):
            add("transition-all-ban", "P1", offset, "transition: all animates every property", "Name the properties, for example transform and opacity.")
        if LOOP.search(line):
            add("gratuitous-loop-animation", "P1", offset, "Endless bounce or ping animation", "Animate only real state changes.")
        if PULSE.search(line) and not re.search(r"skeleton|loading|shimmer|placeholder", f"{path.name} {line}", re.I):
            pulses.append(offset)
        nearby = "\n".join(lines[max(0, index - 3): index + 1])
        match = DEFAULT_CTA.search(line)
        if match and CTA_CONTEXT.search(nearby):
            add("default-tailwind-blue-cta", "P1", offset, f"Default button color {match.group(0)}", "Use var(--accent) with var(--accent-fg).")
        if HOVER_SCALE.search(line) and re.search(r"card|panel|tile|article|rounded", line, re.I):
            add("hover-scale-card", "P1", offset, "A card grows on hover", "Change its border or surface; keep scale for :active.")
        for css, tailwind in SHADOW.findall(line):
            value = css or tailwind.replace("_", " ")
            blur = SHADOW_BLUR.search(value)
            if blur and float(blur.group(1)) >= 24 and any(_is_neon(c, a) and c not in allowed for c, a in _colors_in(value)):
                add("neon-glow-shadow", "P1", offset, f"Colored glow with {blur.group(1)}px blur", "Use a 1px border or a surface step.")
        if has_copy:
            match = PLACEHOLDER.search(re.sub(r"placeholder=(\"[^\"]*\"|'[^']*')", "", line))
            if match:
                add("placeholder-copy", "P0", offset, f"Placeholder text: '{match.group(0)}'", "Write real content for this product.")
            match = BUZZWORD.search(line)
            if match and not re.search(r"<\w[^<>\"']*$", line[: match.start()]):  # A bare attribute is not copy.
                add("buzzword-copy", "P1", offset, f"Hype word: '{match.group(0)}'", "Say what it does with a concrete verb or number.")
            for match in DIALOG.finditer(line):
                name = match.group(1) or match.group(2)
                own = not match.group(1) and re.search(rf"\b(?:function|const|let|var|import)\b[^;=\n]*\b{name}\b", text)
                if not own:
                    add("blocking-dialog-api", "P0", offset, f"Blocking browser dialog {name}()", "Show the message inline or in an accessible dialog.")
                    break
        offset += len(line) + 1
    if len(pulses) > 2:
        add("gratuitous-loop-animation", "P1", pulses[0], f"{len(pulses)} pulsing elements that are not skeletons", "Keep pulse for loading placeholders.")

    for match in CSS_GRADIENT.finditer(text):
        found = {c for c, alpha in _colors_in(match.group(0)) if alpha > 0.15} - allowed
        generic = {c for c in found if colors.is_ai_hue(c) or c in NEON_CYANS}
        if len(generic) >= 2 or (generic and any(colors.is_generic_accent(c) for c in found - generic)):
            add("ai-purple-gradient", "P0", match.start(), "Purple, indigo or cyan CSS gradient", "Use a solid surface, or one accent fading from 16% to 0.")
    for match in HEADING.finditer(text):
        if GRADIENT_TEXT.search(match.group(0)):
            add("gradient-heading-text", "P0", match.start(), "Heading with gradient text", "Use solid var(--text-primary).")
    for match in FONT_FAMILY.finditer(text):
        names = [n.strip(" '\"").lower() for n in match.group(1).split(",") if n.strip()]
        rule = text[text.rfind("}", 0, match.start()) + 1: match.start()]
        if names and all(n in GENERIC_FONTS for n in names) and "@font-face" not in rule:
            add("generic-font-only", "P1", match.start(), f"Only system fonts: {match.group(1).strip()[:60]}", "Load the font pair of DESIGN.md.")
    if has_copy:
        for match in UI_TEXT.finditer(text):
            hits = EMOJI.findall(match.group(2))
            if match.group(1).lower() in ("span", "label"):
                hits = [h for h in hits if h in STOCK_EMOJI]
            if hits:
                add("emoji-ui-icon", "P0", match.start(), f"Emoji used as an icon: {hits[0]}", "Use an icon from the project's icon set, or no icon.")
        for match in INPUT.finditer(text):
            if re.search(r"\btype=[\"'](?:email|tel)[\"']", match.group(0)) and not re.search(r"autocomplete", match.group(0), re.I):
                add("missing-autocomplete", "P1", match.start(), "An email or phone field that the browser cannot fill in", 'Add autocomplete="email" or "tel", and a name.')
        match = ZOOM.search(text)
        if match:
            add("zoom-blocked", "P1", match.start(), "The page does not let people zoom", "Remove user-scalable and maximum-scale from the viewport tag.")
        page = re.search(r"<head\b[^>]*>.*?</head>", text, re.S | re.I)
        if page and suffix in {".html", ".htm"} and not re.search(r"name=[\"']theme-color", page.group(0), re.I):
            add("missing-theme-color", "P1", page.start(), "The browser bar of a phone keeps its default color", 'Add <meta name="theme-color"> with the background of the page.')
        for match in RAW_JSON.finditer(text):
            if "ld+json" in text[max(0, match.start() - 200): match.end()]:
                continue  # Structured data for search engines.
            viewer = re.search(r"json|debug|code|viewer|inspector", path.stem, re.I)
            add("raw-json-dump", "P1" if viewer else "P0", match.start(), "Raw JSON shown to the user", "Render the fields as text, a list or a table.")
    return issues


LIBRARIES = {"gsap": ("gsap",), "motion": ("motion", "framer-motion"), "three": ("three", "@react-three/fiber")}


def missing_technique(workspace: Path, design: Path | None) -> list[dict]:
    """The library that DESIGN.md chose for its motion and that nothing in the project loads. Without it the design is quietly built as something less."""
    line = re.search(r"(?m)^Technique: *(.+)$", design.read_text(encoding="utf-8", errors="replace")) if design and design.is_file() else None
    wanted = [t for t in re.findall(r"\w+", line.group(1)) if t in LIBRARIES] if line else []
    if not wanted:
        return []
    package = read_json(workspace / "package.json", {}) or {}
    has = {*(package.get("dependencies") or {}), *(package.get("devDependencies") or {})}
    code = "\n".join(_read(p) or "" for p in ui_files(workspace)[:400])
    return [gate.issue("missing-technique", f"DESIGN.md builds its motion with {t}, and nothing here installs or loads it", severity="P0", file="package.json",
                       fix_hint=f"Install {LIBRARIES[t][0]} and use it for the signature. If package.json is outside your scope, ask for it: do not go on without the library.")
            for t in wanted if not has & set(LIBRARIES[t]) and not re.search(rf"(?:from|src=|import)[^\n]{{0,120}}\b{t}\b", code)]


def lint(workspace: Path, names: list[str] | None, design: Path | None) -> tuple[list[dict], int]:
    """Issues and number of files read. `names` limits the scan to those files."""
    allowed = {h.upper() for h in HEX.findall(design.read_text(encoding="utf-8", errors="replace"))} if design and design.is_file() else set()
    files = changed_files(workspace, names) if names is not None else ui_files(workspace)
    issues, motion, reduced, count = [], None, False, 0
    for path in files:
        text = _read(path)
        if text is None:
            continue
        count += 1
        rel = path.relative_to(workspace).as_posix()
        issues += scan(path, rel, text, allowed)
        match = MOTION.search(text)
        if match and motion is None:
            motion = (rel, text.count("\n", 0, match.start()) + 1)
        reduced = reduced or bool(REDUCED.search(text))
    if motion and not reduced and names is not None:
        # The guard usually lives in a global stylesheet that this task did not touch.
        others = sorted(ui_files(workspace), key=lambda p: p.suffix.lower() not in STYLES)[:400]
        reduced = any(REDUCED.search(p.read_text(encoding="utf-8", errors="replace")) for p in others)
    if motion and not reduced:
        issues.append(gate.issue("missing-reduced-motion", "There is motion but nothing handles prefers-reduced-motion", severity="P1",
                                 file=motion[0], line=motion[1], fix_hint="Add a @media (prefers-reduced-motion: reduce) block."))
    issues += missing_technique(workspace, design) if count else []
    unique = {(i["rule"], i["file"], i["line"]): i for i in reversed(issues)}
    return sorted(unique.values(), key=lambda i: (i["severity"], i["file"], i["line"], i["rule"])), count


def main() -> int:
    start = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--changed-file", type=Path, help="JSON list of workspace-relative files to scan")
    parser.add_argument("--design", type=Path)
    args = parser.parse_args()
    names = read_json(args.changed_file) if args.changed_file else None
    names = [str(n) for n in names] if isinstance(names, list) else None
    root = args.workspace.resolve()
    issues, count = lint(root, names, args.design if args.design and inside(root, args.design) else None)
    issues += detector.scan(root, changed_files(root, names) if names is not None else ui_files(root))
    if not count:
        return gate.emit(gate.result(GATE, "SKIPPED", skip_reason="No UI files to check", duration_s=time.monotonic() - start))
    p0 = sum(i["severity"] == "P0" for i in issues)
    summary = f"{count} UI files, {p0} blocking, {len(issues) - p0} advisory"
    return gate.emit(gate.result(GATE, "FAIL" if p0 else "PASS", summary, issues=issues, duration_s=time.monotonic() - start))


if __name__ == "__main__":
    raise SystemExit(main())
