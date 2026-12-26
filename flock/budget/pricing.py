"""USD estimates. Subscriptions get one too, for comparison, but only API accounts spend the budget."""
from __future__ import annotations

from flock.adapters.streams import Usage

# USD per million tokens: input, cached input, output. Override them in [pricing."model"]. Checked on 2026-12-26 for Gemini and Claude.
RATES = {
    "gpt-6-luna": (0.5, 0.05, 2.0), "gpt-5.6-luna": (0.5, 0.05, 2.0), "gpt-6.1-sol": (2.5, 0.25, 10.0), "gpt-6.3-astra": (5.0, 0.5, 25.0),
    "gemini-4-neon": (3.0, 0.15, 15.0), "gemini-4-carbon": (4.0, 0.2, 20.0), "gemini-4-hydrogen": (1.5, 0.075, 7.5), "gemini-helium": (1.5, 0.075, 7.5),
    "claude-fable": (8.0, 0.2, 40.0), "claude-opus": (4.0, 0.2, 20.0), "claude-sonnet": (2.0, 0.1, 10.0),
    "claude-haiku": (0.5, 0.05, 2.5),  # What it costs with more than 100,000 tokens of conversation. Below that, a fifth.
    "mock": (0.0, 0.0, 0.0),
}
RATES |= {name.removeprefix("claude-"): rate for name, rate in RATES.items() if name.startswith("claude-")}  # Claude Code's short names.
DEFAULT = (3.0, 0.3, 15.0)


def estimate(model: str, usage: Usage, overrides: dict | None = None) -> float:
    if usage.cost_usd is not None:
        return round(usage.cost_usd, 6)
    table = dict(RATES)
    for name, r in (overrides or {}).items():
        table[name.lower()] = (r.get("input_per_1m", 3.0), r.get("cached_per_1m", 0.3), r.get("output_per_1m", 15.0))
    name = (model or "").lower()
    # The longest matching prefix wins, so "gpt-6-luna-x" never falls into a shorter family.
    match = max((k for k in table if name.startswith(k)), key=len, default=None)
    fresh, cached, output = table[match] if match else DEFAULT
    return round(((usage.input_tokens - usage.cached_tokens) * fresh + usage.cached_tokens * cached
                  + usage.output_tokens * output) / 1e6, 6)
