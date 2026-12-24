# Rules for every agent

- **Git.** One branch and worktree per worker (`agent/<alias>`). Humans merge to `main`.
- **Contract.** If `docs/CONTRACT.md` exists, it is read-only for agents. To change it, post a `blocker`;
  a human edits it after agreeing.
- **Talking.** Your own subagents: native tools only. Other apps on this laptop: `scripts/agentctl.sh`.
  Another laptop: `scripts/gh_bus.sh`. Details: `.claude/skills/teamwork/SKILL.md`.
- **Launching other models/apps** ("run an agent on codex/grok/another model", blind or parallel agents):
  invoke the `teamwork` skill FIRST and use `scripts/agentctl.sh spawn --tool <claude|codex|grok|agy|...> --model M`.
  Check `scripts/agentctl.sh usage` first.
  **Before the first spawn, be `main`:** run `scripts/agentctl.sh list` and `scripts/teamwork.sh status`. If `main` is
  missing/DEAD or the router is stopped, run `scripts/teamwork.sh up --orch-external=claude --detach` yourself (no need
  to ask). Without it worker reports, timers and the other laptop's mail go nowhere. Mail hooks bind at session start,
  so after registering mid-session tell the human to open a fresh session, and use `scripts/agentctl.sh inbox` meanwhile.
  Full how-to and alternatives: the "Be `main` before you spawn" section of the `teamwork` skill.
- **`tmux`** in a managed agent's shell is its own private server (isolated via `TMUX_TMPDIR`): use it as you like;
  even `tmux kill-server` cannot reach the team or your own session. Give nested sub-agents their own
  `TMUX_TMPDIR` if they run destructive `tmux` tests. Other agents are only reached with `scripts/agentctl.sh`.
- **No secrets or personal data** in code, commits, history, issues or messages. Keys go in `.env`,
  local datasets in `data/` (both ignored by git).
