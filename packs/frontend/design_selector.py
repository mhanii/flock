"""Pick a visual direction for a goal and render it as the DESIGN.md contract."""
from __future__ import annotations

import argparse
import csv
from functools import lru_cache
from pathlib import Path
import re
from urllib.parse import quote_plus
import zlib

import design_recipes
import palette as colors

PACK = Path(__file__).resolve().parent
TOKENS = (
    "--bg", "--surface", "--surface-elevated", "--border", "--text-primary", "--text-secondary",
    "--accent", "--accent-fg", "--success", "--warn", "--danger",
)
SECTIONS = ("## 1. Typography", "## 2. Semantic Palette", "## 3. Spatial System & Surfaces", "## 4. First Viewport")
MIN_LINES, MAX_LINES = 50, 100
RECENT = 8            # How many past projects are kept apart from the next one.
CURATED_BONUS = 5     # A curated preset wins unless a catalog entry fits clearly better.

# Styles that read as a gimmick or as generic AI output. Used only when the goal names them.
GIMMICKS = {
    "neumorphism", "glassmorphism", "claymorphism", "aurora-ui", "retro-futurism", "skeuomorphism", "liquid-glass",
    "zero-interface", "y2k-aesthetic", "cyberpunk-ui", "ai-native-ui", "memphis-design", "vaporwave",
    "dimensional-layering", "hud-sci-fi-fui", "pixel-art", "spatial-ui-visionos", "gen-z-chaos-maximalism",
    "biomimetic-organic-2-0", "tactile-digital-deformable-ui", "interactive-cursor-design",
    "voice-first-multimodal", "gradient-mesh-aurora-evolved", "chromatic-aberration-rgb-split",
    "3d-and-hyperrealism", "bento-box-grid", "brutalism", "anti-polish-raw-aesthetic", "3d-product-preview",
    "parallax-storytelling",
}
GENERIC_FONTS = {"arial", "roboto", "inter", "helvetica", "poppins", "montserrat", "open sans", "system-ui"}
NOVELTY_FONTS = {
    "orbitron", "press start 2p", "great vibes", "comic neue", "russo one", "righteous", "share tech mono",
    "syncopate", "lexend mega", "amatic sc", "caveat", "kalam", "cinzel", "poiret one", "baloo 2", "fredoka",
    "varela round", "abril fatface", "exo", "calistoga", "anton", "bebas neue",
}
FALLBACK_BODY = "Public Sans"
_NOISE = re.compile(r"neon|glow|gradient|glass|blur|purple|violet|iridescent|glitch|shadow|vibrant|ai-", re.I)


def meta(text: str, key: str) -> str:
    match = re.search(rf"(?im)^{re.escape(key)}:\s*(.+)$", text)
    return match.group(1).strip() if match else ""


def read_tokens(text: str) -> dict[str, str]:
    """The custom properties of the first :root block of a DESIGN.md."""
    block = re.search(r":root\s*\{([^}]*)\}", text)
    return {k: v.strip() for k, v in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block.group(1) if block else "")}


def validate(text: str) -> list[str]:
    """Problems of a DESIGN.md. An empty list means it honours the contract."""
    lines = len(text.splitlines())
    errors = [] if MIN_LINES <= lines <= MAX_LINES else [f"must have {MIN_LINES}-{MAX_LINES} lines, has {lines}"]
    errors += [f"missing section: {s}" for s in SECTIONS if s not in text]
    found = read_tokens(text)
    missing = [t for t in TOKENS if t not in found]
    return errors + ([f"missing token: {t}" for t in missing] if missing else colors.contrast_errors(found))


def _pick(options: tuple[str, ...], seed: str) -> str:
    return options[zlib.crc32(seed.encode()) % len(options)]


def _hex(value: str | None) -> str | None:
    value = (value or "").strip()
    return value.upper() if colors.HEX.match(value) else None


def build_palette(row: dict | None, *, dark: bool, seed: str, brand: str | None = None) -> dict[str, str]:
    """A readable palette from a catalog row, without template blues, AI purples or tinted canvases."""
    row = row or {}
    canvas = _hex(row.get("Background"))
    if canvas is None or colors.is_dark(canvas) != dark:
        canvas = "#111417" if dark else "#FAFAF8"
    hue, _, _ = colors.hsl(canvas)
    neutral = "#111417" if dark else "#FAFAF7"
    bg = neutral if 215 <= hue <= 340 else colors.mix(canvas, neutral, 0.65)
    paper, ink = ("#FFFFFF", "#141414") if not dark else ("#F2F4F5", "#0C0E10")

    accent = brand
    for candidate in (row.get("Primary"), row.get("Accent")):
        value = _hex(candidate)
        if accent is None and value and not colors.is_generic_accent(value) and colors.contrast(value, bg) >= 2.6:
            accent = value
    accent = accent or _pick(colors.DARK_ACCENTS if dark else colors.LIGHT_ACCENTS, seed)
    accent = colors.readable(accent, [bg], 3.0)

    surface = colors.mix(bg, paper, 0.04 if dark else 1.0)
    elevated = colors.mix(bg, paper, 0.09) if dark else colors.mix(bg, ink, 0.045)
    levels = [bg, surface, elevated]
    status = ("#4ADE80", "#FACC15", "#F87171") if dark else ("#15803D", "#92600A", "#B42318")
    return {
        "--bg": bg,
        "--surface": surface,
        "--surface-elevated": elevated,
        "--border": colors.mix(bg, paper if dark else ink, 0.17 if dark else 0.13),
        "--text-primary": colors.readable(paper if dark else ink, levels, 12.0 if dark else 10.0),
        "--text-secondary": colors.readable(colors.mix(paper if dark else ink, bg, 0.34), levels, 4.8),
        "--accent": accent,
        "--accent-fg": colors.ink_on(accent),
        "--success": colors.readable(status[0], levels, 4.5),
        "--warn": colors.readable(status[1], levels, 4.5),
        "--danger": colors.readable(status[2], levels, 4.5),
    }


@lru_cache(maxsize=None)
def _table(name: str) -> tuple[dict, ...]:
    with (PACK / "db" / f"{name}.csv").open("r", encoding="utf-8-sig", newline="") as handle:
        return tuple(csv.DictReader(handle))


def _best_row(rows, words: set[str], *fields: str) -> dict | None:
    """The row that shares most words with the goal, or None when nothing matches."""
    words = words - design_recipes.STOPWORDS
    score, best = max(((len(words & design_recipes.tokens(" ".join(r[f] for f in fields))), -i)
                       for i, r in enumerate(rows)), default=(0, 0))
    return rows[-best] if score else None


def choose_fonts(words: set[str], seed: str) -> tuple[str, str, str]:
    """Heading font, body font and stylesheet URL."""
    def usable(row: dict) -> bool:
        heading = row["Heading Font"].lower()
        script = heading.startswith("noto ") and row["Font Pairing Name"].split()[0].lower() not in words
        return heading not in GENERIC_FONTS | NOVELTY_FONTS and not script

    rows = [r for r in _table("typography") if usable(r)]
    row = _best_row(rows, words, "Font Pairing Name", "Mood/Style Keywords", "Best For")
    if row is None:
        neutral = [r for r in rows if not r["Heading Font"].lower().startswith("noto ") and "Sans" in r["Category"]]
        row = neutral[zlib.crc32(seed.encode()) % len(neutral)]
    heading, body, url = row["Heading Font"].strip(), row["Body Font"].strip(), row["Google Fonts URL"].strip()
    if body.lower() in GENERIC_FONTS:
        body = FALLBACK_BODY
        own = re.search(rf"family={re.escape(quote_plus(heading))}[^&]*", url)
        url = (f"https://fonts.googleapis.com/css2?{own.group(0) if own else 'family=' + quote_plus(heading)}"
               f"&family={quote_plus(body)}:wght@400;500;600;700&display=swap")
    return heading, body, url


def _dials(words: set[str]) -> tuple[int, int, int]:
    """Variance, motion and density, from 1 to 10."""
    if words & {"dashboard", "analytics", "finance", "audit", "ops", "admin", "devtool", "monitoring", "inventory"}:
        return 3, 3, 8
    if words & {"landing", "editorial", "portfolio", "gallery", "showcase", "fashion", "luxury", "storytelling"}:
        return 8, 6, 3
    if words & {"consumer", "social", "game", "playful", "community", "fitness"}:
        return 6, 6, 5
    return 5, 4, 5


def _render(style: dict, words: set[str], *, brand: str | None, theme: str | None) -> str:
    """A catalog style as a full DESIGN.md, sized and spaced for its density."""
    sid, title = style["Style ID"], style["Style Category"].strip()
    prefers_dark = style["Preferred Mode"].strip() == "dark" or re.search(r"dark (mode|theme)|sci-fi", style["Keywords"], re.I)
    dark = theme == "dark" or (theme is None and bool(prefers_dark))
    seed = f"{sid}:{' '.join(sorted(words))}"
    row = _best_row(_table("colors"), words, "Product Type")
    pal = build_palette(row, dark=dark, seed=seed, brand=brand)
    heading, body, url = choose_fonts(words, seed)
    style_words = design_recipes.tokens(f"{title} {style['Keywords']} {style['Best For']}")
    variance, motion, density = _dials(words if words & style_words else words | style_words)
    if density >= 8:
        sizes = ("26px / 1.15", "15px / 1.35", "14px / 1.5", "12px / 1.35", "13px / 1.4")
        space, rhythm = "4, 8, 12, 16, 20, 24, 32", "tight rows, `12px`-`16px` panel padding, aligned columns"
    elif density <= 3:
        sizes = ("clamp(40px, 6.4vw, 80px) / 1.02", "28px / 1.15", "17px / 1.6", "13px / 1.4", "15px / 1.4")
        space, rhythm = "4, 8, 16, 24, 32, 48, 72, 112", "wide margins, one idea per screen, strong scale contrast"
    else:
        sizes = ("clamp(32px, 4.4vw, 52px) / 1.08", "22px / 1.25", "16px / 1.6", "13px / 1.4", "15px / 1.4")
        space, rhythm = "4, 8, 12, 16, 24, 32, 48, 64", "balanced; `32px`-`48px` between sections, `16px` inside groups"
    if style_words & {"swiss", "grid", "brutalist", "editorial", "magazine", "monochrome", "borders", "paper"}:
        radius = "`2px` controls, `2px` panels, `0px` tables and media"
    elif style_words & {"rounded", "organic", "playful", "wellness", "friendly"}:
        radius = "`12px` controls, `18px` panels, `9999px` chips"
    else:
        radius = "`8px` controls, `10px` panels, `4px` badges"
    traits = [k.strip() for k in style["Keywords"].split(",") if not _NOISE.search(k)][:7]
    extra = []
    if words & {"chart", "analytics", "metrics", "dashboard", "finance", "report", "data"}:
        chart = _best_row(_table("charts"), words, "Data Type", "Keywords")
        if chart:
            extra = [f"- Data display: {chart['Best Chart Type']} when it fits the data; one accent series, the rest in ink."]
    tags = sorted(style_words - design_recipes.STOPWORDS)[:10]
    lines = [
        f"Preset: {sid}",
        f"Tags: {', '.join(tags)}",
        "Source: catalog",
        f"Dials: variance={variance}/10 | motion={motion}/10 | density={density}/10",
        f"Recipes: {', '.join(design_recipes.recommend(' '.join(words)))}",
        "Technique: css",
        "",
        f"# Design Contract: {title}",
        "",
        SECTIONS[0],
        f"- Font pairing: `{heading}` (display/headings) + `{body}` (body/UI)" if heading != body
        else f"- Font pairing: `{heading}` (display, headings, body and UI; hierarchy from weight and size)",
        f"- Source: Google Fonts ({url})",
        "- Banned defaults: do not fall back to bare Arial, Roboto or Inter",
        f"- Display / Page title: `{sizes[0]}`, weight `600`, tracking `-0.02em`",
        f"- Section heading: `{sizes[1]}`, weight `600`, tracking `-0.01em`",
        f"- Body copy: `{sizes[2]}`, weight `400`, measure `<= 66ch`",
        f"- UI label / Meta: `{sizes[3]}`, weight `500`",
        f"- Numeric values: `{sizes[4]}`, `font-variant-numeric: tabular-nums`",
        "",
        SECTIONS[1],
        "```css",
        ":root {",
        *[f"  {token}: {pal[token]};" for token in TOKENS],
        "}",
        "```",
        "- Color discipline: `--accent` marks the primary action, the active state and the focus ring. Nothing else.",
        "- Status colors only describe real states and always come with a word or an icon.",
        "- Never introduce colors outside these tokens.",
        "",
        SECTIONS[2],
        f"- Direction: {', '.join(traits)}" if traits else f"- Direction: {title}",
        f"- Spacing scale (4px base): `{space}`",
        f"- Border radius: {radius}",
        "- Elevation strategy: flat surface steps and `1px solid var(--border)` lines; a shadow only on floating layers",
        f"- Density: {rhythm}",
        "- Motion: `160ms cubic-bezier(0.22, 1, 0.36, 1)` on controls, `:active { transform: scale(0.97) }`; no "
        "`transition: all`, no idle loops; honor `prefers-reduced-motion: reduce`",
        "- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)` offset `2px`) and `disabled`",
        *extra,
        "",
        SECTIONS[3],
        "- Desktop (`1440x900`): slim top bar, then the real product or its most convincing evidence, with content already loaded.",
        "- Mobile (`390x844`): one column, controls of at least `44x44px`, no horizontal overflow.",
        "- First 3 seconds clarity: one line that says what this is and for whom, believable data, one obvious primary action.",
        "- Primary focal element: the main workspace, product image or data view. Only one per screen.",
        "- Elements that MUST NOT be wrapped in cards:",
        "  - Top navigation bar (hairline divider only)",
        "  - Page title, supporting line and primary action",
        "  - The main list, table, editor or media",
        "  - Filters, tabs and footer",
        "- Anti-slop rule: no gradient banners, no decorative blobs, no row of three identical icon cards, no filler copy.",
    ]
    return "\n".join(lines) + "\n"


@lru_cache(maxsize=None)
def catalog() -> tuple[dict, ...]:
    """Curated presets first, then the catalog styles meant for the web."""
    items = []
    for path in sorted((PACK / "presets").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        items.append({"id": path.stem, "text": text, "style": None, "dark": colors.is_dark(read_tokens(text)["--bg"]),
                      "strong": design_recipes.tokens(meta(text, "Tags")), "weak": set(), "named": set()})
    for row in _table("styles"):
        if row["Status"] == "deprecated" or row["Type"] not in ("General", "BI/Analytics"):
            continue
        title = design_recipes.tokens(row["Style Category"]) - {"ui", "design", "style", "aesthetic"}
        items.append({"id": row["Style ID"], "text": None, "style": row, "dark": None,
                      "strong": design_recipes.tokens(row["Best For"]) - design_recipes.STOPWORDS,
                      "weak": design_recipes.tokens(row["Keywords"]) - design_recipes.STOPWORDS, "named": title})
    return tuple(items)


def score(item: dict, words: set[str], theme: str | None) -> int:
    words = words - design_recipes.STOPWORDS
    points = 3 * len(words & item["strong"]) + len(words & item["weak"])
    if item["style"] is None:
        points += CURATED_BONUS if points else 2
        if theme and item["dark"] != (theme == "dark"):
            points -= 8
    elif item["named"] and item["named"] <= words:
        points += 12  # The goal asks for this style by name.
    return points


def _theme(goal: str) -> str | None:
    if re.search(r"\b(dark|oscur[oa])\b", goal, re.I):
        return "dark"
    return "light" if re.search(r"\blight (mode|theme)\b|\b(modo|tema|fondo) claro\b", goal, re.I) else None


def _brand(goal: str) -> str | None:
    """A brand color written in the goal wins over any catalog accent."""
    for value in re.findall(r"#[0-9A-Fa-f]{6}\b", goal):
        _, saturation, lightness = colors.hsl(value)
        if saturation > 0.25 and 0.12 < lightness < 0.9:
            return value.upper()
    return None


def select(goal: str, history: list[str] | None = None, preset: str = "") -> tuple[str, str]:
    """Return (preset id, DESIGN.md text) for a goal, away from what the user got recently."""
    words, theme, brand = design_recipes.tokens(goal), _theme(goal), _brand(goal)
    items = catalog()
    if preset:
        chosen = next((i for i in items if i["id"] == preset), None)
        if chosen is None:
            raise ValueError(f"Unknown design preset: {preset}")
    else:
        recent = set((history or [])[-RECENT:])
        pool = [i for i in items if i["id"] not in recent
                and (i["id"] not in GIMMICKS or (i["named"] and i["named"] <= words))]
        chosen = min(pool, key=lambda i: (-score(i, words, theme), i["style"] is not None,
                                          zlib.crc32((goal + i["id"]).encode())))
    text = chosen["text"] or _render(chosen["style"], words, brand=brand, theme=theme)
    if chosen["text"] and brand:
        text = _rebrand(text, brand)
    errors = validate(text)
    if errors:
        raise ValueError(f"Preset {chosen['id']} breaks the contract: {'; '.join(errors)}")
    return chosen["id"], text


def _rebrand(text: str, brand: str) -> str:
    accent = colors.readable(brand, [read_tokens(text)["--bg"]], 3.0)
    text = re.sub(r"(--accent:\s*)#\w{6}", rf"\g<1>{accent}", text, count=1)
    return re.sub(r"(--accent-fg:\s*)#\w{6}", rf"\g<1>{colors.ink_on(accent)}", text, count=1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--search", default="", help="Show the five best presets for a text")
    args = parser.parse_args()
    items = list(catalog())
    if args.search:
        words, theme = design_recipes.tokens(args.search), _theme(args.search)
        items = sorted(items, key=lambda i: -score(i, words, theme))[:5]
    for item in items:
        print(f"{item['id']} ({'curated' if item['style'] is None else 'catalog'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
