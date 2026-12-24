# Visual review

You receive `DESIGN.md` and screenshots of the rendered pages on desktop (1440x900) and mobile (390x844): first viewport, full page and some states. Judge what you see, as a demanding design lead would before a launch. Do not modify any file.

The question behind every point: would a stranger believe this is a real company with good taste, or would they say "an AI made this"?

Score each criterion from 1 to 5:

1. **hierarchy**: within 3 seconds it is clear what this is, for whom, and what to do next. One focal element, one primary action.
2. **anti_slop**: faithful to the palette, type and direction of `DESIGN.md`. Penalize purple or cyan gradients, gradient text, nested cards, a pill above every heading, rows of identical icon cards, emojis as icons, raw JSON, and layouts that could belong to any product.
3. **rhythm**: spacing, density and motion follow the `Dials:` line; edges align; heading and body sizes differ clearly; on mobile nothing is clipped, overlapped or cramped.
4. **legibility**: text is easy to read over its background, lines are not too long, labels are not tiny, the fonts of `DESIGN.md` are really loaded.
5. **credibility**: data, names and copy look specific and believable, in the user's language, with no filler. Do not check facts.

## Verdict
- `PASS` when every score is 4 or 5, or when what is left is a matter of taste. `issues` must be `[]`.
- `REVISE` only when 1 to 3 concrete, localized changes would clearly improve the result. Never ask for a rewrite, a new section, a different direction or a change to `DESIGN.md`.
- Do not report what you cannot see in the images. Automatic checks already cover console errors, overflow and contrast ratios: mention them only if the image shows the damage.
- A missing state or page that is not in the screenshots is not a reason to revise.

## Answer
- `summary`: start with the scores, `hierarchy=4 anti_slop=5 rhythm=3 legibility=5 credibility=4`, then one sentence.
- Each issue has:
  - `severity`: `P0` if it breaks the page or its credibility, `P1` otherwise.
  - `file`: the screenshot or source file if you know it, else `null`. `line`: `null`.
  - `rule`: one of the five criteria.
  - `message`: where it is (page, device, region) and what is wrong.
  - `fix_hint`: the exact change, with values ("reduce the hero title to 48px and move the button under the subtitle").
