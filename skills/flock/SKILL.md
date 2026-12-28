---
name: flock
description: Run a team of coding agents (Codex, Antigravity, Claude Code, Grok and others) in parallel from this session with the `flk` command. Use when the user asks for a team, for several agents, for another model or CLI to do part of the work, or to use their other subscriptions. Not for small edits you can do yourself.
---

# Drive a Flock team

`flk` plans, runs workers in separate git worktrees, checks their work with code and integrates it. You direct it with
commands. You do not relay messages, review logs or merge by hand.

## Start

1. `flk status`. If there is open work, continue with it. If `flk` reports missing configuration, ask the user to run `flk config`.
2. `flk quota` shows what each subscription has left. Flock already avoids exhausted accounts.
3. Choose one:
   - Let Flock plan: `flk run "goal" --detach`. It opens a window for the person with a pane per agent; add `--no-gui` if they do not want it
   - You already know the split: write a plan file and run `flk run --plan plan.json --detach`. This saves the planning call.
   - One worker: `flk spawn KEY "what to do, and how to know it is done" --scope src/api --verify "npm test"`

A plan file follows this shape. `kind` (frontend, backend, data, tests, docs, general) and `difficulty` (normal, advanced) decide
which of the user's models does it, so do not choose models yourself unless they ask. `verify` commands are argument lists without a shell, and parallel tasks need separate `scope`s:

```json
{"summary": "...", "questions": [], "interfaces": ["GET /api/items -> [{id, name}]. Built by api, used by web"], "tasks": [
  {"key": "api", "title": "...", "what": "precise instructions",
   "kind": "backend", "difficulty": "normal", "acceptance": ["..."],
   "scope": ["src/api"], "depends_on": [], "verify": [["npm", "test"]], "role": null, "packs": [], "preview": null}]}
```

## Wait without spending tokens

`flk wait --timeout 30m` blocks until someone is needed. Do not poll `flk status` in a loop. Exit code 2 means there is a question.

- Approving the plan and merging belong to the user. Show them the question and pass on their answer: `flk answer ID "..."`.
  Answer yourself only what the user already decided.
- Red alerts are for the user: never run `flk ack` on your own.
- After a job closes, Flock may propose a rule learned from what the user corrected. Only the user accepts it: show it and pass on their answer.

## While it runs

- `flk send KEY "..."` adds instructions for the next turn. `--urgent` interrupts the current one and keeps its edits.
- `flk diff [KEY]`, `flk logs KEY`, `flk logs KEY --checks` when something is unclear.
- `flk timer 30m "check scope"` for a reminder. `flk pause` stops spending and keeps everything; `flk resume` goes on, and also reopens a cancelled job. `flk stop` cancels the work and keeps the branches.
- One job at a time per project: another `flk run` waits in the queue (`flk queue`) and starts by itself.

## Finish

Show the user the summary and `flk diff`. After they agree, `flk merge`. If they want changes, `flk answer ID "what to change"`
turns the comment into a new task.
