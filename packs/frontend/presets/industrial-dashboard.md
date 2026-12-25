Preset: industrial-dashboard
Tags: operations, iot, fleet, logistics, hardware, energy, sre, security, pipeline, admin, inventory, monitoring, factory, delivery
Source: curated
Dials: variance=2/10 | motion=3/10 | density=9/10
Recipes: charts-data-viz, agentic-ui
Technique: css

# Design Contract: Industrial Dashboard

## 1. Typography
- Font pairing: `IBM Plex Sans` (UI/headings) + `IBM Plex Mono` (telemetry, readouts, timestamps, IDs)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `22px / 1.2`, `IBM Plex Sans`, weight `600`, tracking `-0.01em`
- Section heading: `13px / 1.3`, `IBM Plex Sans`, weight `600`, uppercase tracking `0.05em`
- Body copy: `13px / 1.5`, `IBM Plex Sans`, weight `400`, measure `<= 72ch`
- UI label / Meta: `11px / 1.35`, `IBM Plex Mono`, weight `500`
- Numeric / Readout: `14px / 1.3`, `IBM Plex Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #0F1419;
  --surface: #161D24;
  --surface-elevated: #1E2730;
  --border: #2B3744;
  --text-primary: #E6EDF3;
  --text-secondary: #8B9BAE;
  --accent: #FF9A4D;
  --accent-fg: #111315;
  --success: #4ADE80;
  --warn: #EAC54F;
  --danger: #F87171;
}
```
- Color discipline: industrial dark slate base with one `--accent` reserved for active controls/primary actions; semantic status colors strictly denote real operational states.
- Never introduce arbitrary colors outside these semantic tokens.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 20, 24, 32`
- Border radius: compact `4px` controls/panels, `2px` status badges, `0px` split-pane dividers
- Elevation strategy: high-density functional blocks separated by `1px solid var(--border)` grid lines and crisp surface stepping
- Shadows: none on static panels; solid border elevation only for overlays/dialogs
- Density: tight operational dashboard with strict tabular alignment and scannable status pills
- Motion: `140ms cubic-bezier(0.22, 1, 0.36, 1)` crisp state transitions, `:active { scale: 0.97 }`; ban `transition-all` and idle loops; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)`), and `disabled` (`opacity: 0.45`)

## 4. First Viewport
- Desktop (`1440x900`): compact telemetry bar across the top (system state, key counts, primary action) over a structured operational split view showing live entity status and real action controls with zero login wall.
- Mobile (`390x844`): prioritized status summary strip, `>= 44x44px` control buttons, compact stacked rows with aligned monospaced readouts, and zero horizontal scroll.
- First 3 seconds clarity: live operational status summary, actionable table/queue with semantic badges, and an accented primary trigger.
- Primary focal element: the live operational control table / status split workspace.
- Elements that MUST NOT be wrapped in cards:
  - Top telemetry/status bar (flush strip with `1px` bottom rule)
  - Primary split-pane workspace dividers (straight grid borders, no nested rounded cards)
  - Status footer / heartbeat bar
  - Inline filter controls and pagination strip
- Anti-slop rule: no glowing neon shadows, no fake sci-fi SVG decorations, no equal-sized empty stat boxes.
