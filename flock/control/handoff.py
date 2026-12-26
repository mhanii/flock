"""What an agent leaves to the one that takes its place: another account cannot open its conversation."""
from __future__ import annotations

from flock.adapters import registry, streams
from flock.common import io

STEPS, WORDS = 15, 900


def digest(chat: dict | None) -> str:
    """The last things that it did and said, from the log of its turn. '' if it did nothing."""
    try:
        with open(chat["log"], "rb") as log:
            log.seek(chat["log_from"] or 0)
            raw = log.read((chat["log_to"] or 0) - (chat["log_from"] or 0) if chat["log_to"] else -1)
        parser = streams.PARSERS[registry.get(chat["tool"])["stream"]]()
    except (OSError, TypeError, KeyError, ValueError):
        return ""
    steps, said = [], ""
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            step = parser.feed(line)
        except Exception:  # The engine has already dealt with an event that cannot be read.
            continue
        if step and (not steps or steps[-1] != step):
            steps.append(step)
        said = parser.out.text or said
    lines = [f"- {s}" for s in steps[-STEPS:]]
    if len(steps) > STEPS:
        lines.insert(0, f"- ({len(steps) - STEPS} steps before these)")
    if said:
        lines.append(f"Its last words: {io.clip(said, WORDS)}")
    return "\n".join(lines)
