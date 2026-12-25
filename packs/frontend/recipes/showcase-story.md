# Showcase: a story people can touch

## Essentials
- Tell one real case from start to end with one hero object that travels through it (a letter, a receipt, an order). People follow objects, not diagrams.
- It plays by itself once, quickly (6-12s), and then belongs to the user: replay, pause, jump to a step, open any step for detail.
- One state drives everything: `step` in a single store or reducer. The scene, the text and the controls all render from it, so jumping and going back always work.
- Stage it: anticipation (150ms), action (400-700ms), reaction of someone else (200ms), rest. Overlap beats by 80-120ms. Never move everything at once.
- The travelling object ends in a place kept empty for it. At no moment does it cover text, a label or a button.
- The user's decision is the climax: the scene waits, the choice is large and clear, and each choice has its own visible consequence, including changing the proposal.
- The page works before, during and after the animation. With reduced motion it opens on the finished state with the same controls.

## Composition for impact
- For a company, the first viewport says what it does and for whom before anything plays; the scene is its evidence.
- Give the scene about half of the part it lives in. Crop, overlap or bleed something past an edge; avoid a centered box with air around it.
- Extreme scale contrast: one very large thing, few medium, small text that is still readable (13px or more).
- Depth from overlap, size and parallax of a few pixels, not from blur and glow.
- Sections after the hero each prove one claim with a different composition: a close-up, a comparison, a list you can operate.

## Technique
- Use the Web Animations API or CSS transitions driven by `data-step`. Add `motion` only in a React project. Move objects between places by measuring both rectangles and animating `transform`.
- Keep a timer list and clear it on pause, jump and unmount. Pause when the tab is hidden.
- A path that draws itself: `pathLength="1"`, `stroke-dasharray: 1`, `stroke-dashoffset` from 1 to 0.

## Common failures
- An intro that blocks the page, text that only appears after a scroll, autoplay that never ends, five effects of equal strength.
