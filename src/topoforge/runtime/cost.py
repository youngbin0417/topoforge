"""Token → USD accounting.

The table is a *default* for the models named in ``ModelPolicy``. Local (vLLM/Ollama) models
are priced at zero by adding them here with ``$0``; ``config/pricing.toml`` supersedes this
table in Phase 2 and carries the ``pricing_version`` that reports must cite.
"""

from __future__ import annotations

PRICING_VERSION = "default-2026-12-14"

# USD per 1M tokens: (input, output).
DEFAULT_PRICING: dict[str, tuple[float, float]] = {
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "o4-mini": (1.10, 4.40),
}


class PricingError(ValueError):
    """A model has no price. Silently pricing it at zero would understate cost."""


def cost_usd(
    model: str,
    tokens_in: int,
    tokens_out: int,
    *,
    pricing: dict[str, tuple[float, float]] | None = None,
) -> float:
    table = DEFAULT_PRICING if pricing is None else pricing
    rate = table.get(model)
    if rate is None:
        raise PricingError(f"no price for model '{model}'; add it to the pricing table")
    return (tokens_in * rate[0] + tokens_out * rate[1]) / 1_000_000.0


__all__ = ["DEFAULT_PRICING", "PRICING_VERSION", "PricingError", "cost_usd"]
