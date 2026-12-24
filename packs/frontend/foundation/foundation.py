"""Turn DESIGN.md into a CSS file: tokens, type scale, reset, focus ring and reduced motion."""
from __future__ import annotations

import argparse
from pathlib import Path
import re

_ROLES = (("display", r"display|page title"), ("heading", r"section heading"), ("body", r"body"),
          ("label", r"ui label|meta"), ("numeric", r"numeric|readout|code"))
_DEFAULTS = {
    "display": ("40px", "1.1", "600", "-0.02em"), "heading": ("22px", "1.25", "600", "-0.01em"),
    "body": ("16px", "1.6", "400", "0"), "label": ("13px", "1.4", "500", "0"), "numeric": ("14px", "1.4", "400", "0"),
}
_SANS = 'system-ui, -apple-system, "Segoe UI", sans-serif'
_MONO = 'ui-monospace, "Cascadia Code", Menlo, monospace'

_BASE = """
*, *::before, *::after { box-sizing: border-box; }
* { margin: 0; }
html { -webkit-text-size-adjust: 100%; text-size-adjust: 100%; }
body {
  min-height: 100dvh;
  background: var(--bg);
  color: var(--text-primary);
  font: var(--weight-body) var(--text-body) / var(--leading-body) var(--font-body);
  -webkit-font-smoothing: antialiased;
}
h1, h2, h3 { color: var(--text-primary); font-family: var(--font-display); text-wrap: balance; overflow-wrap: break-word; }
h1 { font-size: var(--text-display); line-height: var(--leading-display); font-weight: var(--weight-display); letter-spacing: var(--tracking-display); }
h2, h3 { line-height: var(--leading-heading); font-weight: var(--weight-heading); letter-spacing: var(--tracking-heading); }
h2 { font-size: var(--text-heading); }
h3 { font-size: calc((var(--text-heading) + var(--text-body)) / 2); }
p, li { text-wrap: pretty; overflow-wrap: break-word; }
p { max-width: var(--measure); }
small, label, th { font-size: var(--text-label); line-height: var(--leading-label); font-weight: var(--weight-label); }
code, kbd, pre { font-family: var(--font-mono); font-size: var(--text-numeric); }
table { width: 100%; border-collapse: collapse; }
table, time, .tabular { font-variant-numeric: tabular-nums; }
th { text-align: start; color: var(--text-secondary); }
img, picture, svg, video, canvas { display: block; max-width: 100%; }
img, video { height: auto; }
button, input, select, textarea { font: inherit; letter-spacing: inherit; color: inherit; }
button { cursor: pointer; }
:disabled { cursor: not-allowed; opacity: 0.45; }
a { color: inherit; text-underline-offset: 0.2em; }
[hidden] { display: none !important; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
::selection { background: var(--accent); color: var(--accent-fg); }
@media (pointer: coarse) { button, select, input:not([type="checkbox"], [type="radio"]) { min-height: 44px; } }
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { animation-duration: 1ms !important; animation-iteration-count: 1 !important; transition-duration: 1ms !important; scroll-behavior: auto !important; }
}
"""


def _line(text: str, pattern: str) -> str:
    match = re.search(rf"(?im)^- (?:[^:\n]*?)(?:{pattern})[^:\n]*:\s*(.+)$", text)
    return match.group(1) if match else ""


def tokens_css(design: str, *, fonts: bool = True) -> str:
    """CSS for a DESIGN.md. `fonts=False` leaves out the font import, for projects that load them another way."""
    block = re.search(r":root\s*\{([^}]*)\}", design)
    if not block:
        raise ValueError("DESIGN.md has no :root block with the palette")
    variables = [f"{name}: {value.strip()};" for name, value in re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", block.group(1))]
    dark = re.search(r"--bg:\s*#([0-9a-fA-F]{2})", block.group(1))
    variables.append(f"color-scheme: {'dark' if dark and int(dark.group(1), 16) < 0x60 else 'light'};")

    names = re.findall(r"`([^`]+)`", _line(design, "font pairing"))
    display = names[0] if names else None
    second = names[1] if len(names) > 1 else display
    mono = second if second and re.search(r"mono|code", second, re.I) else None
    body = display if mono else second
    variables += [
        "--font-display: " + (f'"{display}", ' if display else "") + _SANS + ";",
        "--font-body: " + (f'"{body}", ' if body else "") + _SANS + ";",
        "--font-mono: " + (f'"{mono}", ' if mono else "") + _MONO + ";",
    ]
    for role, pattern in _ROLES:
        line = _line(design, pattern)
        size, leading, weight, tracking = _DEFAULTS[role]
        # The size is everything before " / ", which may be a clamp() with commas.
        scale = re.search(r"`([^`]+?)\s*/\s*([\d.]+)`", line)
        if scale:
            size, leading = scale.groups()
        found = re.search(r"weight `(\d+)`", line)
        weight = found.group(1) if found else weight
        found = re.search(r"tracking `(-?[\d.]+em)`", line)
        tracking = found.group(1) if found else tracking
        variables += [f"--text-{role}: {size};", f"--leading-{role}: {leading};",
                      f"--weight-{role}: {weight};", f"--tracking-{role}: {tracking};"]
    measure = re.search(r"(\d+ch)", _line(design, "body"))
    variables.append(f"--measure: {measure.group(1) if measure else '66ch'};")
    steps = re.search(r"`([\d, ]+)`", _line(design, "spacing scale"))
    for index, step in enumerate((steps.group(1) if steps else "4, 8, 12, 16, 24, 32, 48").split(","), 1):
        variables.append(f"--space-{index}: {step.strip()}px;")
    radii = re.findall(r"`(\d+px)`", _line(design, "border radius"))
    variables += [f"--radius-control: {radii[0] if radii else '8px'};",
                  f"--radius-panel: {radii[1] if len(radii) > 1 else '10px'};",
                  "--ease-out: cubic-bezier(0.22, 1, 0.36, 1);", "--duration-control: 160ms;"]

    url = re.search(r"https://fonts\.googleapis\.com/[^\s)]+", design)
    head = f'@import url("{url.group(0)}");\n\n' if fonts and url else ""
    return head + ":root {\n" + "\n".join(f"  {v}" for v in variables) + "\n}\n" + _BASE


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--design", type=Path, default=Path("DESIGN.md"))
    parser.add_argument("--out", type=Path, required=True, help="CSS file to write")
    parser.add_argument("--no-fonts", action="store_true", help="Leave out the Google Fonts import")
    args = parser.parse_args()
    if args.out.exists():
        print(f"{args.out} already exists; it was not changed")
        return 1
    css = tokens_css(args.design.read_text(encoding="utf-8"), fonts=not args.no_fonts)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(css, encoding="utf-8", newline="\n")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
