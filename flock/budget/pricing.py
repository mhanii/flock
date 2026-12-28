"""USD estimates. Subscriptions get one too, for comparison, but only API accounts spend the budget."""
from __future__ import annotations

from flock.adapters.streams import Usage

# USD per million tokens: input, cached input, output. Override them in [pricing."model"]. Checked on 2026-12-26.
# OpenAI charges more for a request of over 272,000 tokens. Not counted: a turn only says the sum of its requests.
RATES = {
    "gpt-6.3-astra": (8.0, 0.4, 40.0), "gpt-6.2-astra": (8.0, 0.4, 40.0), "gpt-6-astra": (10.0, 1.0, 50.0),
    "gpt-6.2-sol": (2.0, 0.1, 10.0), "gpt-6.1-sol": (2.0, 0.1, 10.0), "gpt-6-sol": (2.0, 0.2, 10.0), "gpt-5.6-sol": (5.0, 0.5, 30.0),
    "gpt-6.1-terra": (1.0, 0.05, 5.0), "gpt-5.6-terra": (2.0, 0.2, 12.0), "gpt-6-luna": (0.1, 0.01, 0.5), "gpt-5.6-luna": (0.2, 0.02, 1.2),
    "gemini-4-neon": (3.0, 0.15, 15.0), "gemini-4-carbon": (4.0, 0.2, 20.0), "gemini-4-hydrogen": (1.5, 0.075, 7.5), "gemini-helium": (1.5, 0.075, 7.5),
    "claude-fable": (8.0, 0.2, 40.0), "claude-opus": (4.0, 0.2, 20.0), "claude-sonnet": (2.0, 0.1, 10.0),
    "claude-haiku": (0.5, 0.05, 2.5),  # What it costs with more than 100,000 tokens of conversation. Below that, a fifth.
    "grok-4.7": (2.0, 0.5, 6.0), "grok-4.6": (2.0, 0.5, 6.0), "grok-4.5": (2.0, 0.3, 6.0), "grok-4.3": (1.25, 0.2, 2.5),
    "mock": (0.0, 0.0, 0.0),
}
RATES |= {name.removeprefix("claude-"): rate for name, rate in RATES.items() if name.startswith("claude-")}  # Claude Code's short names.
DEFAULT = (3.0, 0.3, 15.0)


def _rate(name: str, table: dict) -> tuple[float, float, float]:
    # The longest matching prefix wins, so "gpt-6-luna-x" never falls into a shorter family.
    match = max((k for k in table if name.startswith(k)), key=len, default=None)
    return table[match] if match else DEFAULT


def estimate(model: str, usage: Usage, overrides: dict | None = None) -> float:
    if usage.cost_usd is not None:
        return round(usage.cost_usd, 6)
    table = dict(RATES)
    for name, r in (overrides or {}).items():
        usual = _rate(name.lower(), RATES)
        table[name.lower()] = tuple(r.get(key, rate) for key, rate in zip(("input_per_1m", "cached_per_1m", "output_per_1m"), usual))
    fresh, cached, output = _rate((model or "").lower(), table)
    return round(((usage.input_tokens - usage.cached_tokens) * fresh + usage.cached_tokens * cached
                  + usage.output_tokens * output) / 1e6, 6)
