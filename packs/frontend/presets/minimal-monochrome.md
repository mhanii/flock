Preset: minimal-monochrome
Tags: minimal, studio, portfolio, architecture, legal, research, search, assistant, chat, focus, property, gallery, consulting, museum
Source: curated
Dials: variance=5/10 | motion=4/10 | density=4/10
Recipes: anti-slop-craft, motion-physics

# Design Contract: Minimal Monochrome

## 1. Typography
- Font pairing: `Manrope` (display/headings/UI) + `JetBrains Mono` (metadata, timestamps, shortcuts)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `36px / 1.1`, `Manrope`, weight `700`, tracking `-0.03em`
- Section heading: `18px / 1.3`, `Manrope`, weight `600`, tracking `-0.015em`
- Body copy: `15px / 1.6`, `Manrope`, weight `400`, measure `<= 66ch`
- UI label / Meta: `12px / 1.4`, `JetBrains Mono`, weight `500`
- Numeric values: `14px / 1.4`, `JetBrains Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #FAFAFA;
  --surface: #FFFFFF;
  --surface-elevated: #F0F0F0;
  --border: #E2E2E2;
  --text-primary: #0A0A0A;
  --text-secondary: #5C5C5C;
  --accent: #0A0A0A;
  --accent-fg: #FFFFFF;
  --success: #166534;
  --warn: #854D0E;
  --danger: #991B1B;
}
```
- Color discipline: zero chromatic noise; semantic colors (`--success`/`--warn`/`--danger`) appear solely in tiny status dots or inline validation messages.
- Never introduce arbitrary colors outside these semantic tokens.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 24, 32, 48, 64`
- Border radius: `6px` controls and inputs, `8px` dialogs, `4px` inline tags
- Elevation strategy: pure contrast, stepped neutral surfaces (`--bg` -> `--surface` -> `--surface-elevated`), and razor-thin `1px solid var(--border)` rules
- Shadows: none on page layout; crisp single-pixel border for popovers and drawers
- Density: balanced whitespace where hierarchy comes strictly from typographic weight, scale, and alignment
- Motion: `160ms cubic-bezier(0.22, 1, 0.36, 1)` subtle border/opacity/transform feedback, `:active { scale: 0.97 }`; ban `transition-all`; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)` offset `2px`), and `disabled` (`opacity: 0.4`)

## 4. First Viewport
- Desktop (`1440x900`): clean monochrome header with restrained navigation, bold typographic title paired with one sharp black primary CTA, and a crisp hairline-ruled list/workspace immediately visible.
- Mobile (`390x844`): uncluttered vertical flow with `16px`–`20px` margins, legible `Manrope` hierarchy, `>= 44x44px` tap targets, and zero horizontal overflow.
- First 3 seconds clarity: unmistakable contrast between headline, live list/result area, and single solid-black action button.
- Primary focal element: the uncluttered primary workspace / structured result list.
- Elements that MUST NOT be wrapped in cards:
  - Top navigation bar and breadcrumb line
  - Page headline, subtitle, and primary CTA group
  - Primary item list (rows separated by `1px` bottom borders directly on `--bg`)
  - Inline filter/sort controls and keyboard shortcut hints
- Anti-slop rule: no colored gradients, no gratuitous icons beside every heading, no nested box-inside-box borders.
