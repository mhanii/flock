Preset: playful-consumer
Tags: consumer, social, habit, game, travel, community, learning, planner, task, lifestyle, todo, list, recipe, pet, fitness, booking, playful
Source: curated
Dials: variance=6/10 | motion=6/10 | density=5/10
Recipes: motion-physics, components-registry

# Design Contract: Playful Consumer

## 1. Typography
- Font pairing: `Plus Jakarta Sans` (display/headings) + `DM Sans` (body/UI copy)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=DM+Sans:opsz,wght@9..40,400;9..40,500;9..40,600;9..40,700&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `34px / 1.12`, `Plus Jakarta Sans`, weight `800`, tracking `-0.025em`
- Section heading: `20px / 1.25`, `Plus Jakarta Sans`, weight `700`, tracking `-0.015em`
- Body copy: `15px / 1.55`, `DM Sans`, weight `400`, measure `<= 64ch`
- UI label / Meta: `13px / 1.35`, `DM Sans`, weight `600`
- Numeric values: `15px / 1.3`, `Plus Jakarta Sans`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #FFFDF7;
  --surface: #FFFFFF;
  --surface-elevated: #F7F1E4;
  --border: #E2DACA;
  --text-primary: #1F1A17;
  --text-secondary: #5E564E;
  --accent: #C22F63;
  --accent-fg: #FFFFFF;
  --success: #15803D;
  --warn: #92600A;
  --danger: #B42318;
}
```
- Color discipline: keep 85%+ of pixels calm warm white; apply `--accent` thoughtfully to primary CTAs, active chips, and progress highlights.
- Never introduce arbitrary colors outside these semantic tokens.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 20, 24, 32, 48`
- Border radius: generous and consistent — `14px` inputs/buttons, `18px` surfaces/modals, `9999px` filter chips and badges
- Elevation strategy: crisp `2px solid var(--border)` tactile outlines and subtle tonal lifts (`--surface-elevated`), avoiding muddy drop shadows
- Shadows: optional hard `0 2px 0 var(--border)` button press edge; zero large blurred shadows
- Density: friendly breathing room with warm, concise microcopy and obvious touch ergonomics
- Motion: `180ms cubic-bezier(0.22, 0.9, 0.26, 1)` press/hover transitions, `:active { transform: scale(0.96); }`; ban `transition-all`; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active` (subtle `translateY(1px)`), `focus-visible` (`2px solid var(--accent)` offset `2px`), and `disabled`

## 4. First Viewport
- Desktop (`1440x900`): friendly navigation bar, concise welcome hero with direct action composer (no sign-up wall), and live seeded items right beside or immediately below the fold.
- Mobile (`390x844`): thumb-friendly controls (`>= 44x44px`), concise headline, single prominent action button, and scrollable list with zero overflow.
- First 3 seconds clarity: approachable 1-sentence value hook, pre-populated realistic items, and one cheerful primary button.
- Primary focal element: the primary interactive composer / core user action widget.
- Elements that MUST NOT be wrapped in cards:
  - Top navigation bar (flush on `--bg` with subtle bottom divider)
  - Hero welcome heading and supporting line
  - Horizontal category/filter chips (sit inline directly on `--bg`)
  - Empty-state guidance text (centered directly inside the open canvas)
- Anti-slop rule: no rainbow gradients, no generic clipart SVG blobs, no corporate filler copy.
