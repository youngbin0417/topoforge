"""Pareto frontier extraction over archive elites (SPEC §6.3).

Three objectives: ``pass_rate`` up, ``cost_usd_per_run`` down, ``p95_latency_ms`` down. Only
SLA-satisfying elites are considered; when none satisfies the SLA the whole archive is used and
the result says ``sla_satisfied: false`` instead of pretending.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from ..eval.metrics import FitnessWeights, Metrics, SlaSpec, fitness, sla_ok
from .map_elites import Elite

Objective = Literal["cost", "latency", "balanced"]


def dominates(left: Metrics, right: Metrics) -> bool:
    """Weak dominance with at least one strict improvement."""
    no_worse = (
        left.pass_rate >= right.pass_rate
        and left.cost_usd_per_run <= right.cost_usd_per_run
        and left.p95_latency_ms <= right.p95_latency_ms
    )
    strictly_better = (
        left.pass_rate > right.pass_rate
        or left.cost_usd_per_run < right.cost_usd_per_run
        or left.p95_latency_ms < right.p95_latency_ms
    )
    return no_worse and strictly_better


def front_members(elites: Sequence[Elite], sla: SlaSpec) -> tuple[list[Elite], bool]:
    satisfying = [elite for elite in elites if sla_ok(elite.metrics, sla)]
    pool = satisfying if satisfying else list(elites)
    members: list[Elite] = []
    seen: set[str] = set()
    for candidate in pool:
        if candidate.genome.genome_id in seen:
            continue
        if any(
            dominates(other.metrics, candidate.metrics) for other in pool if other is not candidate
        ):
            continue
        members.append(candidate)
        seen.add(candidate.genome.genome_id)
    members.sort(
        key=lambda elite: (
            -elite.metrics.pass_rate,
            elite.metrics.cost_usd_per_run,
            elite.metrics.p95_latency_ms,
            elite.genome.genome_id,
        )
    )
    return members, bool(satisfying)


def pareto_document(
    elites: Sequence[Elite],
    *,
    sla: SlaSpec,
    weights: FitnessWeights,
    track: str,
    generated_at: str,
) -> dict[str, Any]:
    members, satisfied = front_members(elites, sla)
    return {
        "track": track,
        "generated_at": generated_at,
        "sla": sla.model_dump(),
        "sla_satisfied": satisfied,
        "front": [
            {
                "rank": rank,
                "genome_id": elite.genome.genome_id,
                "fitness": fitness(elite.metrics, sla, weights),
                "generation": elite.generation,
                **elite.metrics.as_report_row(),
            }
            for rank, elite in enumerate(members, start=1)
        ],
    }


def select(
    elites: Sequence[Elite], objective: Objective, *, sla: SlaSpec, weights: FitnessWeights
) -> Elite | None:
    """The genome the emitter would take: SLA-satisfying when possible (SPEC §6.3)."""
    if not elites:
        return None
    satisfying = [elite for elite in elites if sla_ok(elite.metrics, sla)]
    pool = satisfying if satisfying else list(elites)
    if objective == "cost":
        return min(
            pool,
            key=lambda elite: (
                elite.metrics.cost_usd_per_run,
                -elite.metrics.pass_rate,
                elite.metrics.p95_latency_ms,
                elite.genome.genome_id,
            ),
        )
    if objective == "latency":
        return min(
            pool,
            key=lambda elite: (
                elite.metrics.p95_latency_ms,
                -elite.metrics.pass_rate,
                elite.metrics.cost_usd_per_run,
                elite.genome.genome_id,
            ),
        )
    return min(
        pool,
        key=lambda elite: (
            -fitness(elite.metrics, sla, weights),
            elite.metrics.cost_usd_per_run,
            elite.metrics.p95_latency_ms,
            elite.genome.genome_id,
        ),
    )


__all__ = ["Objective", "dominates", "front_members", "pareto_document", "select"]
