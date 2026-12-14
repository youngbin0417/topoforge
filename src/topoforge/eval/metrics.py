"""Metrics, percentiles, fitness and SLA (SPEC §5.1, §5.9).

Every metric carries ``provider_mode`` and ``n_items``; a number without both cannot enter a
report (AGENTS §6.1). Percentiles are nearest-rank with no interpolation, because that is what
the SPEC promises and what two runs of the same data can be compared against.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

# ``simulated`` is a deterministic stand-in model with a modelled error profile. Like
# ``fixture`` it is never a performance measurement; it exists so a structural experiment has a
# ranking to look at (scripts/reflective_ablation.py). It is tagged, never quoted.
ProviderMode = Literal["fixture", "replay", "real", "simulated"]
LatencySource = Literal["server", "client", "inproc"]


class SlaSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_pass_rate: float = 0.95
    max_p95_latency_ms: int = 20_000
    max_cost_usd_per_run: float = 0.03
    max_schema_violation_rate: float = 0.005


class FitnessWeights(BaseModel):
    """Penalty weights of the scalar fitness (SPEC §5.1). Changing them changes comparability."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    latency: float = 0.5
    cost: float = 0.5
    schema_violation: float = 1.0


class Metrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_mode: ProviderMode
    n_items: int
    latency_source: LatencySource = "inproc"
    pass_rate: float = 0.0
    p95_latency_ms: float = 0.0
    p95_planner_overhead_ms: float = 0.0
    cost_usd_per_run: float = 0.0
    tokens_in_per_run: float = 0.0
    tokens_out_per_run: float = 0.0
    schema_violation_rate: float = 0.0

    def as_report_row(self) -> dict[str, float | int | str]:
        return {
            "provider_mode": self.provider_mode,
            "n_items": self.n_items,
            "latency_source": self.latency_source,
            "pass_rate": self.pass_rate,
            "p95_latency_ms": self.p95_latency_ms,
            "p95_planner_overhead_ms": self.p95_planner_overhead_ms,
            "cost_usd_per_run": self.cost_usd_per_run,
            "schema_violation_rate": self.schema_violation_rate,
        }


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile: ``L[ceil(q*N) - 1]``, no interpolation."""
    if not values:
        return 0.0
    if not 0.0 < q <= 1.0:
        raise ValueError("q must be in (0, 1]")
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def fitness(metrics: Metrics, sla: SlaSpec, weights: FitnessWeights) -> float:
    """``pass_rate - penalties``; SLA breaches cost, they do not disqualify (SPEC §5.1)."""
    score = metrics.pass_rate
    if sla.max_p95_latency_ms > 0:
        score -= weights.latency * max(0.0, metrics.p95_latency_ms / sla.max_p95_latency_ms - 1.0)
    if sla.max_cost_usd_per_run > 0:
        score -= weights.cost * max(0.0, metrics.cost_usd_per_run / sla.max_cost_usd_per_run - 1.0)
    score -= weights.schema_violation * metrics.schema_violation_rate
    return score


def sla_ok(metrics: Metrics, sla: SlaSpec) -> bool:
    return (
        metrics.pass_rate >= sla.min_pass_rate
        and metrics.p95_latency_ms <= sla.max_p95_latency_ms
        and metrics.cost_usd_per_run <= sla.max_cost_usd_per_run
        and metrics.schema_violation_rate <= sla.max_schema_violation_rate
    )


def mean_metrics(values: Sequence[Metrics]) -> Metrics:
    """Average repeats (k samples) for final-candidate comparison (SPEC §5.8)."""
    if not values:
        raise ValueError("mean_metrics needs at least one sample")
    head = values[0]
    count = len(values)
    return Metrics(
        provider_mode=head.provider_mode,
        n_items=head.n_items,
        latency_source=head.latency_source,
        pass_rate=sum(value.pass_rate for value in values) / count,
        p95_latency_ms=sum(value.p95_latency_ms for value in values) / count,
        p95_planner_overhead_ms=sum(value.p95_planner_overhead_ms for value in values) / count,
        cost_usd_per_run=sum(value.cost_usd_per_run for value in values) / count,
        tokens_in_per_run=sum(value.tokens_in_per_run for value in values) / count,
        tokens_out_per_run=sum(value.tokens_out_per_run for value in values) / count,
        schema_violation_rate=sum(value.schema_violation_rate for value in values) / count,
    )


def ci95(values: Sequence[float]) -> tuple[float, float]:
    """Mean and 95% half-width (normal approximation); one sample gives zero width."""
    if not values:
        return 0.0, 0.0
    mean = sum(values) / len(values)
    if len(values) == 1:
        return mean, 0.0
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    return mean, 1.96 * math.sqrt(variance / len(values))


__all__ = [
    "FitnessWeights",
    "LatencySource",
    "Metrics",
    "ProviderMode",
    "SlaSpec",
    "ci95",
    "fitness",
    "mean_metrics",
    "percentile",
    "sla_ok",
]
