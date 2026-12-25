# Frontend rules

The result must look like the work of a company with a good design team, never like a template.

## Who decides
1. What the person asked for. 2. `DESIGN.md`, which is read-only. 3. These rules. 4. The skills of your task context, which teach the craft. Where the task and the words of the person differ, their words win. A lower one gives way to a higher one. Layouts described in the task are guesses of the planner: keep what they let people do, and compose it as `DESIGN.md` and your opening say.

## Build the idea, not only the page
- Start from section 0 of `DESIGN.md`: what this is, for whom and what a visitor must understand. A demo or a team proves the proposition, never replaces it.
- Use the brand name of `DESIGN.md` and no other. The title of the design is not a brand.
- Say to yourself in one sentence what makes this interface memorable, from `DESIGN.md`, and build that first. Everything else stays quiet around it.
- Match the ambition line. `utility`: fast, clear, no show. `product`: one cared-for detail. `showcase`: the signature moment works and is polished.
- The first viewport shows the product doing its job with content already loaded. One focal element, one main action.
- Use its tokens as CSS variables, load its fonts, follow its type scale, spacing and radius; an opening that comes composed has its own sizes. Your task context has a command that writes them.

## Content
- Believable names, amounts, dates and places, in the person's language, with correct accents. No filler, invented statistics or testimonials.
- Buttons say what happens. No hype words.

## Interaction
- Everything that looks clickable works, with hover, active, `focus-visible` and disabled states. Empty, loading and error states exist.
- Validate inline. Never `alert()`, `confirm()` or `prompt()`.
- One animation leads and the rest stays quiet. Controls answer in under 300ms. With `prefers-reduced-motion`, fades may stay and travel goes, but what answers the pointer or the scroll still answers. Install the library that `Technique` names, and no other. If you cannot, say it: never build a smaller version in silence.

## Mobile and accessibility
- Works at 390px without horizontal scroll; touch targets of 44x44px. Mobile is composed, not just stacked.
- Semantic HTML, one `h1`, `lang`, viewport tag, `title`, `alt`, labels. Contrast 4.5:1, 3:1 for large text. Color is never the only signal.

## Never, unless the person asked for it
- Purple or cyan gradients, gradient text, glows and blobs, default blue buttons, emojis as icons, raw JSON on screen.

## Look at your work
- Build the first screen with its signature, alone, and look at it before any other page. If it surprises nobody, change it now.
- When it runs, use the look command of your task context and compare its pictures with `DESIGN.md` as an art director. Fix the three worst things. Two looks at most.
- Add `data-testid` where it applies: `empty-state`, `empty-state-trigger`, `open-modal`, `primary-form`.
- Each `Motion` id of `DESIGN.md` is measured: `data-motion="<id>"` on what moves, `data-motion-trigger="<id>"` on what starts it
- When a review asks for changes, make only those.
