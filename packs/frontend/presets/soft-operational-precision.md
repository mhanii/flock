Preset: soft-operational-precision
Tags: b2b, cockpit, operations, ops, saas, diff, review, approval, agent, workflow, table, audit, invoice, billing, crm, team, booking, enterprise
Source: curated
Dials: variance=3/10 | motion=4/10 | density=7/10
Recipes: anti-slop-craft, components-registry, agentic-ui

# Design Contract: Soft Operational Precision

## 1. Typography
- Font pairing: `Instrument Sans` (display/headings/UI) + `JetBrains Mono` (IDs, currency, diffs, latency, hashes)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Instrument+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `30px / 1.12`, `Instrument Sans`, weight `600`, tracking `-0.03em`
- Section heading: `16px / 1.3`, `Instrument Sans`, weight `600`, tracking `-0.015em`
- Body copy: `15px / 1.55`, `Instrument Sans`, weight `400`, measure `<= 65ch`
- UI label / Meta: `11px / 1.35`, `JetBrains Mono`, uppercase tracking `0.06em`, weight `500`
- Numeric / Diff / Latency: `13px / 1.45`, `JetBrains Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #FAFAFA;
  --surface: #FFFFFF;
  --surface-elevated: #F4F4F5;
  --border: #E8E8E8;
  --text-primary: #0A0A0A;
  --text-secondary: #525252;
  --accent: #17324D;
  --accent-fg: #FFFFFF;
  --success: #047857;
  --warn: #92600A;
  --danger: #C52222;
}
```
- Hairline token note: render crisp `1px solid rgba(0, 0, 0, 0.06)` card/divider rules over `#FAFAFA` canvas (no heavy drop shadows).
- Color discipline: max 1 intentional accent (`<= 2` focal spots/viewport); emerald=verified/pass, amber=human review, red=blocked or failed.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 20, 24, 32, 48`
- Border radius: `8px` controls/inputs, `12px` elevated surfaces, `9999px` tactile pills/status badges
- Elevation strategy: soft surface stepping (`#FAFAFA` -> `#FFFFFF`) with crisp `1px` hairlines; zero blurred drop shadows
- Density: calm, generous breathing room paired with high-density readable tables and structured diffs
- Motion: `--ease-out: cubic-bezier(0.22, 1, 0.36, 1)` (`160ms`), `--ease-tactile: cubic-bezier(0.22, 0.9, 0.26, 1)`; state transitions only (diff approval, blocked step, live step), `:active { transform: scale(0.97); }`; ban `transition-all` and idle loops; honor `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)` offset `2px`), and `disabled` (`opacity: 0.45`)

## 4. First Viewport
- Desktop (`1440x900`): flush hairline header + KPI summary strip (horizontal dividers, not boxed cards) + primary structured table/diff workspace immediately visible with zero login wall.
- Mobile (`390x844`): clean single-column flow, `>= 44x44px` tap targets, stacked diff rows, zero horizontal overflow.
- First 3 seconds clarity: concrete operational status, traced metrics with file/row provenance, and one unmistakable primary action.
- Primary focal element: the live structured review/diff table and action rail.
- Elements that MUST NOT be wrapped in cards:
  - Top navigation bar and breadcrumb strip (flush with `1px` bottom rule)
  - Horizontal KPI summary strip (vertical hairlines directly on `--bg`)
  - Page heading, summary, and inline filter tabs
  - Audit trace rows (hairline bottom dividers inside the primary workspace)
- Anti-slop rule: no purple/indigo/cyan gradients, no eyebrow pill spam, no 3-column identical icon cards, no emojis as UI icons, no raw JSON dumps, no corporate buzzwords.
