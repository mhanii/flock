Preset: editorial-warm-saas
Tags: notes, reading, writing, journal, knowledge, docs, productivity, blog, notebook, book, education, course, wellness, meditation, health, clinic, plant, magazine, newsletter
Source: curated
Dials: variance=6/10 | motion=4/10 | density=4/10
Recipes: anti-slop-craft, components-registry

# Design Contract: Editorial Warm SaaS

## 1. Typography
- Font pairing: `Newsreader` (display/headings) + `Figtree` (body/UI controls)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Newsreader:opsz,wght@6..72,400;6..72,500;6..72,600&family=Figtree:wght@400;500;600;700&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `40px / 1.08`, `Newsreader`, weight `400`, tracking `-0.02em`
- Section heading: `24px / 1.2`, `Newsreader`, weight `400`, tracking `-0.01em`
- Body copy: `16px / 1.65`, `Figtree`, weight `400`, measure `<= 65ch`
- UI label / Meta: `13px / 1.4`, `Figtree`, weight `500`
- Numeric values: `14px / 1.4`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #FAF8F5;
  --surface: #FFFFFF;
  --surface-elevated: #F2EDE4;
  --border: #E4DDD2;
  --text-primary: #1C1917;
  --text-secondary: #57534E;
  --accent: #1F5D4C;
  --accent-fg: #FFFFFF;
  --success: #15803D;
  --warn: #92600A;
  --danger: #B91C1C;
}
```
- Color discipline: calm paper canvas where `--accent` appears only on the primary CTA, selected link rule, and focus ring.
- Never introduce arbitrary colors outside these semantic tokens.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 24, 32, 48, 64`
- Border radius: `10px` inputs/buttons, `12px` content panels, `6px` tags, `9999px` pills
- Elevation strategy: generous whitespace, warm tonal shifts (`--bg` -> `--surface-elevated`), and `1px solid var(--border)` hairline dividers
- Shadows: zero heavy blurred shadows; optional hairline ring only on open popovers/modals
- Density: airy editorial rhythm with `24px`–`32px` vertical separation between sections
- Motion: `180ms cubic-bezier(0.22, 1, 0.36, 1)` for opacity/transform transitions, `:active { scale: 0.97 }`; ban `transition-all`; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)` offset `2px`), and `disabled`

## 4. First Viewport
- Desktop (`1440x900`): clean single-line header above an asymmetric hero + working editor/list canvas grounded in warm paper whitespace, immediately showing seeded domain entries.
- Mobile (`390x844`): comfortable `20px` side padding, clear serif headline, primary CTA button (`>= 44x44px`), and vertical entry list without horizontal overflow.
- First 3 seconds clarity: calm editorial title explaining the problem, realistic seeded note/entry already open or listed, and one clear primary button.
- Primary focal element: the main reading/composer canvas where the user creates or filters entries directly.
- Elements that MUST NOT be wrapped in cards:
  - Hero headline, tagline, and primary CTA block
  - Top navigation bar and footer strip (separated by `1px` bottom/top rules only)
  - Primary reading/editor canvas (lives flush on `--bg` or separated by a left hairline)
  - Simple metadata rows (date, tags, word count) separated by horizontal dividers
- Anti-slop rule: no neon gradients, no generic white-on-gray card grids, no placeholder Latin text.
