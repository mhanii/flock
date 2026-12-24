"""USD estimates. Subscriptions get one too, for comparison, but only API accounts spend the budget."""
from __future__ import annotations

from flock.adapters.streams import Usage

# USD per million tokens: input, cached input, output. Override them in [pricing."model"].
RATES = {
    "gpt-6-luna": (0.5, 0.05, 2.0), "gpt-5.6-luna": (0.5, 0.05, 2.0), "gpt-6.1-sol": (2.5, 0.25, 10.0),
    "gpt-6.3-astra": (5.0, 0.5, 25.0), "claude-sonnet": (3.0, 0.3, 15.0), "sonnet": (3.0, 0.3, 15.0),
    "claude-opus": (15.0, 1.5, 75.0), "opus": (15.0, 1.5, 75.0), "mock": (0.0, 0.0, 0.0),
}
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
