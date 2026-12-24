# Charts and data

## Essentials
- Key figures go in one strip divided by hairlines, not in a row of rounded cards. Each one has a label, the value and what it is compared with.
- One series in `--accent`, the rest in ink or muted ink. `--success` and `--danger` only for real gains and losses.
- Horizontal guides only, `1px` in `--border`. No vertical grid, no thick axes, no shadows, no rainbow palette.
- Numbers use `tabular-nums`, align right and carry their unit once, in the header or on the top tick.
- Label the lines directly when there are few. A legend is the second choice.
- The chart container has `min-width: 0` so it never pushes the page sideways on a phone.
- Never invent data to fill a chart. With no data, show an empty state that says what will appear.

## Choosing the form
- Change over time: line. Comparison between items: horizontal bars, sorted. Part of a whole: stacked bar.
- One number that matters: write the number large. Fewer than four points do not need a chart.
- Exact values that people look up: a table with sorting.

## Libraries
- Use the one the project has. Otherwise inline SVG for simple charts, Recharts for React dashboards and ECharts for more than about 500 points or live streams.

## Detail
- Area fill: accent from 16% opacity to 0. Never two hues.
- Tooltip: `--surface`, hairline border, no shadow, with a thin vertical guide.
- Entry animation: once, 400-600ms. None with reduced motion.

## Accessibility
- Give the chart an `aria-label` that says the conclusion ("Revenue rose from 12k to 18k in June").
- Do not tell series apart by color alone: add direct labels or a dash pattern.
- Offer the same data as a table when the exact values matter.
