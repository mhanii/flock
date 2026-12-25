# Characters and avatars

## Essentials
- One family: same head construction, line weight, eyes and light. Change only silhouette (ears, snout, claws), one color and one prop that tells the job.
- Draw them as inline SVG from circles, ellipses and rounded paths, `viewBox="0 0 120 120"`, one component or `<symbol>` per character. Name the groups `head`, `eyes`, `mouth`, `arm`, `prop` so they can move.
- Charm lives in proportion: a big head, small low eyes set wide apart, a tiny mouth, one thing slightly wrong (a crooked tie, glasses too small).
- Each one is recognizable as a 32px black silhouette. If two look alike, change the ears or the prop.
- They serve the message: first what the company or product does, then who does it. Where they appear in a showcase, put them together in one shared scene (a desk, a street, a boat), drawn from the chest up or whole, each at least 180px tall on desktop and overlapping its surroundings. Never one per card, never inside small circles.
- States change the pose, not only a badge: idle (blink every 4-7s, each at its own time), working (eyes on the task, prop moves), talking (mouth, small lean), done (one hop or nod, then rest).
- A character always does something for the interface: points, carries, reads or reacts to the user. Never a sticker in a corner.
- Loops are small (2-3px or 2-3 degrees), stop off screen, and with reduced motion the pose stays still.

## Construction order
1. Body blob and head. 2. Ears or shell. 3. Muzzle or beak in a lighter tint. 4. Eyes: two dots with a tiny highlight. 5. Prop. 6. One shadow shape, always on the same side.
- Outline or no outline, for all of them. Two tones and one accent per character.
- Set `transform-box: fill-box; transform-origin: center` on parts that rotate.

## Personality in words
- Each has a name, a job and a way of speaking in one short line. The horse is blunt, the crab checks everything twice. Keep it in what they say about the work, not in jokes on top of it.

## Accessibility
- Decorative instances are `aria-hidden="true"`; the name and state are text next to them.
