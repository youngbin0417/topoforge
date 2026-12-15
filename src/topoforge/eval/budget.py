"""Budget guards (SPEC §5.11).

A run that stops on budget is still valid evidence, as long as it says so: ``truncated`` is
recorded in the manifest and the report, and the metrics of what did run are kept.
"""

from __future__ import annotations

from dataclasses import dataclass, field


class BudgetGuard:
    """Counts item evaluations and dollars, and names the guard that tripped."""

    def __init__(
        self,
        *,
        max_item_evals: int = 40_000,
        max_usd: float = 8.0,
        max_usd_per_generation: float = 1.0,
    ) -> None:
        self.max_item_evals = max_item_evals
        self.max_usd = max_usd
        self.max_usd_per_generation = max_usd_per_generation
        self.item_evals = 0
        self.usd = 0.0
        self._generation_usd = 0.0
        self.tripped: str | None = None

    def start_generation(self) -> None:
        self._generation_usd = 0.0

    def charge(
        self, *, item_evals: int = 0, cost_usd: float = 0.0, per_generation: bool = True
    ) -> None:
        """Record work against the run and, unless it is preparation, against the generation.

        ``per_generation=False`` is for work that a generation needs *before* its rung ladder —
        the seed baseline and the candidate probe. That work is bounded (a fixed number of items
        times a fixed pool size) and it is what decides how much the ladder is worth spending; if
        it filled the generation's budget, a generation could be starved by its own preparation.
        """
        self.item_evals += item_evals
        self.usd += cost_usd
        if per_generation:
            self._generation_usd += cost_usd
        self._check()

    def _check(self) -> None:
        if self.tripped is not None:
            return
        if self.item_evals >= self.max_item_evals:
            self.tripped = "max_item_evals"
        elif self.usd >= self.max_usd:
            self.tripped = "max_usd"
        elif self._generation_usd >= self.max_usd_per_generation:
            self.tripped = "max_usd_per_generation"

    @property
    def exhausted(self) -> bool:
        return self.tripped is not None

    @property
    def truncated(self) -> bool:
        return self.tripped is not None

    def as_dict(self) -> dict[str, object]:
        return {
            "item_evals": self.item_evals,
            "usd": round(self.usd, 6),
            "max_item_evals": self.max_item_evals,
            "max_usd": self.max_usd,
            "max_usd_per_generation": self.max_usd_per_generation,
            "tripped": self.tripped,
            "truncated": self.truncated,
        }


@dataclass
class BudgetLedger:
    """Per-generation accounting used by the evolution report."""

    per_generation: dict[int, dict[str, float]] = field(default_factory=dict)

    def record(self, generation: int, *, item_evals: int, cost_usd: float) -> None:
        self.per_generation[generation] = {
            "item_evals": float(item_evals),
            "cost_usd": cost_usd,
        }


__all__ = ["BudgetGuard", "BudgetLedger"]
