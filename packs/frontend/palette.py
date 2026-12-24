"""Color math shared by the selector and the linter: WCAG contrast and "generic AI color" detection."""
from __future__ import annotations

import colorsys
import re

HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")

# Accents used when a catalog color is missing, generic or unreadable.
LIGHT_ACCENTS = ("#1F5D4C", "#B4441C", "#9F1239", "#0F5E6B", "#7A4B00", "#24303F", "#4A5A1C", "#8C2F39")
DARK_ACCENTS = ("#F2A65A", "#7FD1AE", "#F28B82", "#E3C567", "#6CC5C1", "#D9E2EC", "#B7C96B", "#F0997D")


def rgb(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    if len(c) in (3, 4):
        c = "".join(ch * 2 for ch in c)
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def to_hex(values) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v))):02X}" for v in values)


def hsl(color: str) -> tuple[float, float, float]:
    """Hue in degrees, saturation and lightness in 0..1."""
    h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in rgb(color)))
    return h * 360, s, l


def mix(a: str, b: str, amount: float) -> str:
    """Move `a` toward `b`; amount 0 keeps a, 1 gives b."""
    return to_hex(x + (y - x) * amount for x, y in zip(rgb(a), rgb(b)))


def luminance(color: str) -> float:
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255 for c in rgb(color))]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def is_dark(color: str) -> bool:
    return luminance(color) < 0.18


def is_ai_hue(color: str) -> bool:
    """Purple, indigo, violet, fuchsia or neon pink with enough saturation to be noticed."""
    h, s, l = hsl(color)
    return 232 <= h <= 332 and s > 0.3 and 0.2 < l < 0.85


def is_generic_accent(color: str) -> bool:
    """Colors that make a page look like an unedited template."""
    h, s, l = hsl(color)
    default_blue = 195 <= h < 232 and s > 0.55 and 0.38 <= l <= 0.72
    neon = 60 < h < 200 and s > 0.9 and l >= 0.45
    return is_ai_hue(color) or default_blue or neon


def readable(color: str, backgrounds: list[str], ratio: float) -> str:
    """Darken or lighten a color until it reaches the ratio on every background."""
    target = "#FFFFFF" if is_dark(backgrounds[0]) else "#000000"
    for step in range(0, 21):
        candidate = mix(color, target, step / 20)
        if all(contrast(candidate, bg) >= ratio for bg in backgrounds):
            return candidate
    return target


def ink_on(color: str) -> str:
    return "#FFFFFF" if contrast("#FFFFFF", color) >= 4.5 else "#111111"


def contrast_errors(tokens: dict[str, str]) -> list[str]:
    """Every text and background pair of a palette that is below its WCAG AA minimum."""
    surfaces = ("--bg", "--surface", "--surface-elevated")
    pairs = [(text, bg, 4.5) for text in ("--text-primary", "--text-secondary") for bg in surfaces]
    pairs += [(status, bg, 4.5) for status in ("--success", "--warn", "--danger") for bg in surfaces[:2]]
    pairs += [("--accent-fg", "--accent", 4.5), ("--accent", "--bg", 3.0)]
    out = []
    for fg, bg, minimum in pairs:
        if not (HEX.match(tokens.get(fg, "")) and HEX.match(tokens.get(bg, ""))):
            out.append(f"{fg} on {bg}: both must be #RRGGBB")
        elif contrast(tokens[fg], tokens[bg]) < minimum:
            out.append(f"{fg} on {bg}: contrast {contrast(tokens[fg], tokens[bg]):.2f} is below {minimum}")
    return out
