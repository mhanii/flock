Preset: swiss-data-first
Tags: data, analytics, finance, table, spreadsheet, report, metrics, benchmark, audit, dashboard, banking, budget, sales, revenue
Source: curated
Dials: variance=2/10 | motion=3/10 | density=8/10
Recipes: charts-data-viz, anti-slop-craft

# Design Contract: Swiss Data-First

## 1. Typography
- Font pairing: `Space Grotesk` (headings/UI) + `IBM Plex Mono` (numbers, table cells, codes)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500;600&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `32px / 1.1`, `Space Grotesk`, weight `700`, tracking `-0.03em`
- Section heading: `16px / 1.3`, `Space Grotesk`, weight `700`, tracking `-0.01em`
- Body copy: `14px / 1.5`, `Space Grotesk`, weight `400`, measure `<= 70ch`
- UI label / Meta: `11px / 1.3`, uppercase tracking `0.06em`, weight `600`
- Numeric / Table cell: `13px / 1.4`, `IBM Plex Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #FFFFFF;
  --surface: #F7F7F5;
  --surface-elevated: #EFEFEC;
  --border: #D4D4D0;
  --text-primary: #111111;
  --text-secondary: #52524E;
  --accent: #C2410C;
  --accent-fg: #FFFFFF;
  --success: #15803D;
  --warn: #92600A;
  --danger: #B91C1C;
}
```
- Color discipline: austere black-and-white grid; `--accent` strictly marks primary action, sorted column indicator, and key callout metric.
- Never introduce arbitrary colors outside these semantic tokens.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 24, 32, 48`
- Border radius: sharp `2px` inputs/buttons, `4px` modals, `0px` table cells and grid rules
- Elevation strategy: zero drop shadows; strict structural hierarchy via `1px solid var(--border)` grid lines and `2px solid var(--text-primary)` section headers
- Shadows: none on static layout; crisp `1px solid var(--text-primary)` frame for open dialogs
- Density: structured high-signal grid favoring sortable real HTML tables over repeated cards
- Motion: `150ms cubic-bezier(0.22, 1, 0.36, 1)` color/underline/transform shifts, `:active { scale: 0.98 }`; ban `transition-all`; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover` (`--surface-elevated`), `active`, `focus-visible` (`2px solid var(--accent)`), and `disabled`

## 4. First Viewport
- Desktop (`1440x900`): crisp masthead with bold title and single primary button, horizontal KPI strip separated by vertical hairlines, filter toolbar, and a real sortable data table immediately visible above the fold.
- Mobile (`390x844`): stacked KPI summary, full-width primary action (`>= 44x44px`), and clean responsive table/row list keeping key columns readable with zero horizontal page overflow.
- First 3 seconds clarity: bold numeric headline KPIs, live filterable table with realistic domain data, and an unmistakable primary action.
- Primary focal element: the primary data table and inline filter toolbar.
- Elements that MUST NOT be wrapped in cards:
  - Top KPI summary strip (use vertical hairline dividers instead of rounded boxes)
  - Primary data table (real `<table>` / semantic grid rows directly on `--bg`)
  - Filter/search toolbar (flush strip with bottom `1px` border)
  - Section headers and inline footnotes
- Anti-slop rule: never replace a real data table with a 3-column grid of rounded KPI cards.
