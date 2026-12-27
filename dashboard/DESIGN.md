Preset: flock-flight-deck
Tags: operations, agents, timeline, review, approval, quota
Source: curated
Dials: variance=4/10 | motion=3/10 | density=7/10
Recipes: agentic-ui, anti-slop-craft

# Design Contract: Flock

A calm control room for a team of agents. The signature is the flight lanes: one line per worker, solid while it
spends, thin while it waits. Everything else is quiet, so the one thing that needs a person stands out.

## 1. Typography
- Font pairing: `Schibsted Grotesk` (headings and UI) + `JetBrains Mono` (keys, times, amounts)
- Source: bundled in `dashboard/fonts`, so the panel works offline
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Page title: `30px / 1.15`, weight `600`, tracking `-0.025em`
- Section heading: `15px / 1.3`, weight `600`
- Body copy: `15px / 1.5`, weight `400`, measure `<= 68ch`
- UI label / Meta: `13px / 1.4`, weight `450`
- Numeric values: `13px / 1.4`, `JetBrains Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #F5F6F2;
  --surface: #FFFFFF;
  --surface-elevated: #EBEDE6;
  --border: #D9DCD2;
  --text-primary: #171C18;
  --text-secondary: #555E56;
  --accent: #A63D12;
  --accent-fg: #FFFFFF;
  --success: #1F6B45;
  --warn: #85590A;
  --danger: #B3261E;
}
```
- Color discipline: `--accent` means "this needs you" and nothing else. Work is ink, checks are a lighter ink.
- Green only marks what is finished and red only what failed.
- A dark version of the same tokens follows the system setting.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 20, 24, 32, 48`
- Border radius: `6px` controls, `10px` the block that needs an answer, `2px` lane segments
- Elevation strategy: hairlines on `--bg`; `--surface` only for the block that needs an answer and for inputs
- Shadows: none
- Motion: `160ms cubic-bezier(0.22, 1, 0.36, 1)` on color and transform; `:active scale(0.98)`; no loops; respect `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (2px ink ring, 2px offset) and `disabled`

## 4. First Viewport
- Every project is on the left, the ones that wait for the person first; below 1320px they become one line on top that scrolls.
- Desktop (`1440x900`): flush header with project, state and autonomy; the pending question if there is one; the lanes; quota and activity in a side column.
- Mobile (`390x844`): one column in the same order, `>= 44x44px` controls, zero horizontal overflow.
- First 3 seconds clarity: what is being built, who is working on what, and whether someone is waiting for me.
- Primary focal element: the pending question when it exists, the lanes otherwise.
- Elements that MUST NOT be wrapped in cards: header, title, lanes, quota and activity.
- Anti-slop rule: no gradients, no status pills on every row, no icon tiles, no invented metrics.
