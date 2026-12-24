Preset: technical-devtool
Tags: devtool, cli, api, telemetry, monitoring, logs, developer, code, infra, agent, database, deployment
Source: curated
Dials: variance=3/10 | motion=4/10 | density=8/10
Recipes: agentic-ui, components-registry

# Design Contract: Technical DevTool

## 1. Typography
- Font pairing: `Geist` (UI/headings) + `JetBrains Mono` (code, IDs, metrics, tables)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `24px / 1.2`, weight `600`, tracking `-0.02em`
- Section heading: `15px / 1.35`, weight `600`, tracking `-0.01em`
- Body copy: `14px / 1.5`, weight `400`, measure `<= 68ch`
- UI label / Meta: `12px / 1.4`, weight `500`, uppercase only for micro-headers
- Code / Numeric: `13px / 1.5`, `JetBrains Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #0B0C0E;
  --surface: #121418;
  --surface-elevated: #1A1D24;
  --border: #262A34;
  --text-primary: #F1F5F9;
  --text-secondary: #94A3B8;
  --accent: #5CC8BE;
  --accent-fg: #06131A;
  --success: #8BCF6B;
  --warn: #FBBF24;
  --danger: #F87171;
}
```
- Color discipline: reserve `--accent` exclusively for the primary CTA, active tab indicator, and focus ring.
- Never introduce arbitrary colors outside these semantic tokens.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 20, 24, 32, 48`
- Border radius: `6px` controls and inputs, `8px` panels, `4px` badges/tags, `9999px` status dots
- Elevation strategy: flat surface stepping (`--bg` -> `--surface` -> `--surface-elevated`) with crisp `1px solid var(--border)` lines
- Shadows: avoid blurred drop shadows on standard panels; reserve subtle shadow only for floating menus/modals
- Density: compact operational rhythm with aligned columns and `12px`–`16px` panel padding
- Motion: `160ms cubic-bezier(0.22, 1, 0.36, 1)` on hover/focus/state transitions, `:active { scale: 0.97 }`; ban `transition-all` and idle loops; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)`), and `disabled` (`opacity: 0.45`)

## 4. First Viewport
- Desktop (`1440x900`): compact top command bar (brand + single primary action) above a crisp 2-pane split workspace showing live output/data immediately with zero login wall.
- Mobile (`390x844`): single-column stacked layout with a pinned primary action button (`>= 44x44px` hit target), collapsible secondary metadata, and zero horizontal scroll.
- First 3 seconds clarity: product purpose headline (1 line), primary interactive workspace with realistic seeded data, and one unmistakably accented primary CTA.
- Primary focal element: the live interactive workspace / output inspector filled with realistic domain entries.
- Elements that MUST NOT be wrapped in cards:
  - Top command/navigation header (border-bottom hairline only)
  - Primary log/output/table workspace (sits directly on `--bg` or flush divider grid)
  - Inline status bar and filter tabs (inline border-bottom active indicator)
  - Page title and helper summary copy (typography directly on `--bg`)
- Anti-slop rule: no decorative SVG blobs, no purple/blue gradient banners, no uniform 3-card feature grids.
