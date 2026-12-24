Preset: editorial-motion-hero
Tags: editorial, landing, hero, showcase, motion, transition, portfolio, gallery, studio, agency, launch, brand, event, photography, music, restaurant, food, hotel, cafe, bakery, 3d
Source: curated
Dials: variance=8/10 | motion=7/10 | density=4/10
Recipes: motion-physics, procedural-3d-shaders, components-registry

# Design Contract: Editorial Motion Hero

## 1. Typography
- Font pairing: `Bricolage Grotesque` (tight display, body and UI) + `JetBrains Mono` (metadata, counters, indices)
- Source: Google Fonts (https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap)
- Banned defaults: do not use bare Arial, Roboto, or unscaled Inter
- Display / Page title: `clamp(44px, 7vw, 88px) / 0.96`, `Bricolage Grotesque`, weight `700`, tracking `-0.045em`
- Section heading: `24px / 1.18`, `Bricolage Grotesque`, weight `600`, tracking `-0.03em`
- Body copy: `16px / 1.55`, `Bricolage Grotesque`, weight `400`, measure `<= 62ch`
- UI label / Meta: `11px / 1.35`, `JetBrains Mono`, uppercase tracking `0.08em`, weight `500`
- Numeric / Index: `13px / 1.4`, `JetBrains Mono`, `font-variant-numeric: tabular-nums`

## 2. Semantic Palette
```css
:root {
  --bg: #FBFAF6;
  --surface: #FFFFFF;
  --surface-elevated: #F1F2F4;
  --border: #DFE1E6;
  --text-primary: #171514;
  --text-secondary: #5B5E66;
  --accent: #E8590C;
  --accent-fg: #171514;
  --success: #15803D;
  --warn: #B45309;
  --danger: #B91C1C;
}
```
- Color discipline: warm editorial paper anchored by near-black ink and a single accent used as the focal point.
- Chrome discipline: subtle `backdrop-blur-md bg-white/75` only on sticky navigation/controls floating over visual stages.

## 3. Spatial System & Surfaces
- Spacing scale (4px base): `4, 8, 12, 16, 24, 32, 48, 64`
- Border radius: `6px` borderless media tiles, `20px` interactive stages/modals, `9999px` pill controls
- Elevation strategy: borderless flat tonal planes (`--bg`, `--surface-elevated`, ink) with crisp `2px solid var(--border)` circular icon controls darkening on hover
- Density: airy gallery rhythm with fluid edge padding (`clamp(16px, 2.2vw, 36px)`) and strong scale contrast
- Motion: `--ease-tactile: cubic-bezier(0.22, 0.9, 0.26, 1)` (controls, `:active { scale: 0.95 }`), `--ease-settle: cubic-bezier(0.35, 0, 0.15, 1)` (stage transitions: Stack and settle, Diagonal shutter, Hinged panel, Expanding iris, View Transitions API); ban `transition-all` and idle loops; honor `prefers-reduced-motion: reduce`
- Interactive states: explicit `hover`, `active`, `focus-visible` (`2px solid var(--accent)` offset `2px`), and `disabled` (`opacity: 0.4`)

## 4. First Viewport
- Desktop (`1440x900`): minimal translucent top bar over a full-bleed asymmetric hero stage (real product media, an interactive transition or a procedural shader), bold tight-tracked headline, micro mono index, and one high-contrast pill CTA with zero login wall.
- Mobile (`390x844`): fluid display headline, centered stage preview with touch-friendly controls (`>= 44x44px`), single-column gallery, zero horizontal overflow.
- First 3 seconds clarity: unmistakable editorial silhouette, one strong focal object, and one immediate primary action.
- Primary focal element: the full-bleed hero stage.
- Elements that MUST NOT be wrapped in cards:
  - Top navigation bar and sticky category filter strip
  - Hero display headline, micro index, and primary CTA group
  - Single-line gallery captions (`Title · Category` directly below borderless tiles)
- Anti-slop rule: no purple/cyan AI gradients, no glowing dark blobs, no uniform 3-card feature bento, no Lorem Ipsum, no emojis as icons.
