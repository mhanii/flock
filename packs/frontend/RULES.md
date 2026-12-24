# Frontend rules

The result must look like the product of a real company with a good design team, never like a template.

## DESIGN.md is the contract
- Read it before writing UI. It is read-only: if it seems wrong, say so in your reply and follow it anyway.
- Every color comes from its tokens (`--bg`, `--surface`, `--surface-elevated`, `--border`, `--text-primary`, `--text-secondary`, `--accent`, `--accent-fg`, `--success`, `--warn`, `--danger`) through CSS variables or the Tailwind theme. No other colors.
- Load the exact fonts it names and use its type scale, spacing, radius and motion curves.
- Your task context gives the command that writes these tokens and a small reset to a CSS file. Use it instead of writing them again.

## Composition
- One focal element and one primary action per screen. A stranger understands what this is within 3 seconds.
- The first viewport shows the real product or content, already loaded. No sign-in wall in front of it.
- Separate with space, then hairlines, then a surface step. Cards only for things that are really separate objects.
- Navigation, page titles, filters and the main list or table are never inside cards.
- Do not repeat the same section layout twice in a row.

## Content
- Believable domain data: names, amounts, dates and places that fit the product and its language and country.
- No Lorem Ipsum, "Item 1", "John Doe", "Acme", invented statistics or fake testimonials.
- Buttons and links say what happens. No hype words ("revolutionary", "seamless", "supercharge", "next-gen").
- All visible text is in the language the user asked for, with correct spelling and accents.

## Interaction
- Every control has hover, active, `focus-visible` and disabled states. No dead buttons or links to nowhere.
- Empty, loading and error states exist. An empty state says what will appear and offers one next step.
- Validate forms inline. Never `alert()`, `confirm()` or `prompt()`.
- Transitions name their properties, stay under 300ms on controls and move only `transform`, `opacity` or `clip-path`.
- Respect `prefers-reduced-motion`.

## Mobile and accessibility
- Works at 390px wide with no horizontal scroll. Touch targets are at least 44x44px.
- Semantic HTML: one `h1`, ordered headings, `main`, `nav`, `button` for actions and `a` for navigation.
- `lang` on `html`, a viewport meta tag, a real `title`, `alt` on images and a label on every input.
- Text contrast is at least 4.5:1. Color is never the only signal.
- Images have dimensions, so the page does not jump while loading.

## Never
- Purple, indigo or cyan gradients, gradient text, neon glows, blurred blobs, default blue buttons.
- Three equal cards with icon, title and two lines. Cards inside cards inside cards. A pill label above every heading.
- Emojis as icons. Use one icon set with a single stroke width.
- `transition: all`, bouncing or pulsing decoration, cards that scale on hover.
- Raw JSON on screen.

## Before you finish
- Add these hooks where they apply, so the check can capture each state: `data-testid="empty-state"`, `"empty-state-trigger"`, `"open-modal"`, `"primary-form"`.
- An automatic check lints the code, opens the pages at 1440x900 and 390x844 and reports overflow, console errors, broken images, contrast and touch targets. Do not start your own server for it.
- When a review asks for changes, make only those changes.
