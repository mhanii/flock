# Components and forms

## Essentials
- Use what the project already has. If it has nothing and uses React, copy source-owned primitives (Radix, Base UI, shadcn/ui); in plain HTML, use native elements: `button`, `dialog`, `details`, `select`.
- Never ship a library's default theme. Bind its colors, radius and borders to the `DESIGN.md` tokens.
- Every control has hover, active, focus-visible and disabled states, and is at least 44x44px on mobile.
- Every input has a visible label. Errors appear next to the field, say how to fix it, and use `aria-invalid` and `role="alert"`.
- The submit button says what happens ("Book table"), shows progress and blocks double clicks.
- Empty, loading and error states are part of the component, not a later task.
- Do not add a second icon set or a second component library.

## Forms
- One column. Group related fields with space, not boxes.
- Use the right `type`, `inputmode` and `autocomplete`. Keep what the user typed after an error.
- Validate on blur and on submit, not on every key.

## Overlays
- A dialog traps focus, closes with Escape and returns focus to its trigger. Native `<dialog>` does this for free.
- Use a dialog only when the user must decide before going on. Otherwise expand in place or use a side panel.

## Tables and lists
- Use a real `<table>` for comparable data. Numbers align right with `tabular-nums`.
- On mobile keep the two or three columns that matter, or turn each row into a stacked list item.

## When importing a component
- Replace hard-coded classes and hex values with tokens. Remove its sample avatars, badges and placeholder text.
- Prefer one self-contained file over a new dependency for a single widget.

## Real components from the shadcn registry, only in React projects with Tailwind
- Use the CLI, without prompts: `npx shadcn@latest search @shadcn -q "dialog"`, `npx shadcn@latest view @shadcn/dialog` to read the source, `npx shadcn@latest add dialog -y` to copy it in.
- `view` before `add`. Take behaviour and accessibility from it, and restyle it completely with the project's tokens.
- Never add a whole page block: it brings its own look.
