# Assistants, reviews and workflows

## Essentials
- Show what the system did in plain verbs ("Read 128 invoices"), with its duration in mono `tabular-nums`. No radar rings, no fake terminals, no raw JSON.
- Three states are enough: done or verified (`--success`), needs a person (`--warn`), blocked (`--danger`). Each one has a word, not only a color.
- A blocked state says the exact reason, the record affected and one way out.
- Approvals show the change first and the buttons after: a clear primary "Approve" and a quieter "Request changes".
- Every generated claim links to its source, as a small mono reference that opens the exact row or file.
- Live updates never move what the user is reading. Reserve the space and use `role="status"`.

## Patterns
- **Steps:** rows divided by hairlines with a status icon, the action, the time on the right and an expandable detail.
- **Before and after:** two columns on desktop, stacked on mobile. Tint removed and added rows softly and keep the text readable.
- **Approval bar:** sticky at the bottom of the panel, never over the content.
- **Composer:** one field that grows with the text, one send button, a visible way to stop. Enter sends, Shift+Enter adds a line.
- **Streaming text:** append without re-rendering the whole answer; stop following the end if the user scrolls up.

## Conversation layout
- The answer is plain text on the page background. Only the user's message gets a surface.
- Suggested prompts are real examples from the domain, four at most, and disappear after the first message.
- Never imitate a human: no invented avatar or typing theatre longer than the real wait.
