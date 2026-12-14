"""ASHA (successive halving) scheduler — SPEC §5.8.

Rungs ``[0.1, 0.3, 1.0]``, η=3, at least ``k_min`` items per rung. Every survivor of a rung is
re-evaluated on the *same* subset as its rivals (paired comparison), which is what makes a
36% item-eval budget find the same best genome as a full sweep.

A candidate is ranked on **every item it has been evaluated on in this run**, not only on the
current rung's subset. Those earlier items were already paid for, and throwing them away is
what let a 20-item first rung decide the whole run: with the Phase 3 operator pool sixteen
candidates tie exactly on 20 items, and the cut then fell on ``genome_id`` — a content hash,
so the best candidate was dropped by hash order rather than by evidence. Pooling keeps the
comparison paired (everyone alive at a rung has seen the same item sets, so the union is the
same for all of them) and costs no extra item evaluations.

Every non-final rung keeps at least ``finalists`` candidates. Without the floor an 18-candidate
run is cut 18 → 6 → 2, so only two reach the final rung and SPEC §5.8's three-way comparison
(repeats, mean ± 95% CI, cost → p95 tie rule) never happens — the configured ``finalists``
count was silently unreachable. The floor is the "spare slot" that keeps a wide tie from
being decided before the full split measures it.

Final candidates are re-evaluated ``repeats`` times and compared on mean ± 95% CI; when the
intervals overlap, the cheaper/faster candidate wins (SPEC §5.8 tie rule). With a
deterministic provider the repeats are cache hits, so the interval collapses to zero and the
tie rule decides on cost then p95 — no fake noise is invented.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..benchmarks.common.protocol import Item
from ..ir import TopologyGenome
from .metrics import FitnessWeights, Metrics, ProviderMode, SlaSpec, ci95, fitness, mean_metrics
from .results import ItemResult
from .runner import Evaluator, aggregate

DEFAULT_RUNGS: tuple[float, ...] = (0.1, 0.3, 1.0)


@dataclass(frozen=True)
class RungOutcome:
    rung: float
    subset_size: int
    executed: int
    survivors: tuple[str, ...]
    # How many distinct items the survivors' ranking was computed on: this rung's subset plus
    # every item an earlier rung already measured for them (``>= subset_size``).
    evidence_size: int = 0


@dataclass(frozen=True)
class AshaResult:
    best: str | None
    survivors: tuple[str, ...]
    metrics: dict[str, Metrics]
    rungs: tuple[RungOutcome, ...]
    item_evals: int
    truncated: bool
    # Failed items of the final rung, per genome: the evidence reflective mutation reads.
    failures: dict[str, tuple[ItemResult, ...]]

    def metrics_for(self, genome_id: str) -> Metrics:
        return self.metrics[genome_id]


def rung_subsets(
    items: Sequence[Item], rungs: Sequence[float], *, k_min: int, seed: int
) -> dict[float, list[Item]]:
    """One paired subset per rung, drawn once from the run seed."""
    if not items:
        raise ValueError("ASHA needs at least one item")
    rng = random.Random(seed)
    subsets: dict[float, list[Item]] = {}
    pool = list(items)
    for rung in rungs:
        size = min(len(pool), max(k_min, round(len(pool) * rung)))
        picked = rng.sample(pool, size) if size < len(pool) else list(pool)
        subsets[rung] = sorted(picked, key=lambda item: item.item_id)
    return subsets


def select_best(
    samples: dict[str, list[Metrics]], sla: SlaSpec, weights: FitnessWeights
) -> str | None:
    """Best mean fitness; overlapping 95% intervals defer to cost, then p95 (SPEC §5.8)."""
    if not samples:
        return None
    stats = {
        genome_id: ci95([fitness(metrics, sla, weights) for metrics in values])
        for genome_id, values in samples.items()
    }
    ranked = sorted(samples, key=lambda genome_id: (-stats[genome_id][0], genome_id))
    top = ranked[0]
    mean_top, half_top = stats[top]
    contenders = [
        genome_id
        for genome_id in ranked
        if stats[genome_id][0] + stats[genome_id][1] >= mean_top - half_top
    ]

    def tie_break(genome_id: str) -> tuple[float, float, str]:
        averaged = mean_metrics(samples[genome_id])
        return (averaged.cost_usd_per_run, averaged.p95_latency_ms, genome_id)

    return min(contenders, key=tie_break)


def _accumulated(results: Mapping[str, ItemResult], provider_mode: ProviderMode) -> Metrics:
    """Metrics over every distinct item a candidate has been measured on in this run."""
    return aggregate([results[item_id] for item_id in sorted(results)], provider_mode=provider_mode)


async def run_asha(
    candidates: Sequence[TopologyGenome],
    items: Sequence[Item],
    evaluator: Evaluator,
    *,
    sla: SlaSpec,
    weights: FitnessWeights,
    rungs: Sequence[float] = DEFAULT_RUNGS,
    eta: int = 3,
    k_min: int = 20,
    seed: int = 0,
    finalists: int = 3,
    repeats: int = 1,
) -> AshaResult:
    if not candidates:
        raise ValueError("ASHA needs at least one candidate")
    subsets = rung_subsets(items, rungs, k_min=k_min, seed=seed)
    by_id = {genome.genome_id: genome for genome in candidates}
    alive = list(dict.fromkeys(genome.genome_id for genome in candidates))
    metrics: dict[str, Metrics] = {}
    # Every item row a candidate has produced in this run, keyed by item id: the evidence its
    # ranking is built on. Revisiting an item overwrites its row, so the map is the paid-for set.
    evidence: dict[str, dict[str, ItemResult]] = {genome_id: {} for genome_id in alive}
    failures: dict[str, tuple[ItemResult, ...]] = {}
    outcomes: list[RungOutcome] = []
    item_evals = 0
    truncated = False
    provider_mode: ProviderMode = "fixture"

    def ranked_by_evidence(pool: Sequence[str]) -> list[str]:
        scores = {
            genome_id: fitness(_accumulated(evidence[genome_id], provider_mode), sla, weights)
            for genome_id in pool
            if evidence[genome_id]
        }
        return sorted(scores, key=lambda genome_id: (-scores[genome_id], genome_id))

    for index, rung in enumerate(rungs):
        evaluated: list[str] = []
        for genome_id in alive:
            guard = evaluator.guard
            if guard is not None and guard.exhausted:
                truncated = True
                break
            result = await evaluator.evaluate(by_id[genome_id], subsets[rung])
            item_evals += result.item_evals
            if result.metrics.n_items == 0:
                # The budget ran out before this candidate was measured: do not rank a zero.
                truncated = True
                break
            provider_mode = result.metrics.provider_mode
            metrics[genome_id] = result.metrics
            for item_row in result.items:
                evidence[genome_id][item_row.item_id] = item_row
            if rung == rungs[-1]:
                failures[genome_id] = tuple(item for item in result.items if not item.passed)
            evaluated.append(genome_id)
            if result.budget_truncated:
                truncated = True
                break
        if not evaluated:
            break
        ranked = ranked_by_evidence(evaluated)
        last = index == len(rungs) - 1
        if last:
            survivors = tuple(ranked[:finalists])
        else:
            # Never cut below `finalists`: the last rung is the only one that sees the full
            # split, so a narrower cut would decide the run on the small subsets.
            keep = max(1, len(ranked) // eta)
            survivors = tuple(ranked[: min(len(ranked), max(keep, finalists))])
        outcomes.append(
            RungOutcome(
                rung=rung,
                subset_size=len(subsets[rung]),
                executed=len(evaluated),
                survivors=survivors,
                evidence_size=max(len(evidence[genome_id]) for genome_id in evaluated),
            )
        )
        alive = list(survivors)
        if truncated:
            break

    final_ids = list(outcomes[-1].survivors) if outcomes else []
    samples: dict[str, list[Metrics]] = {}
    for genome_id in final_ids:
        if genome_id not in metrics:
            continue
        values = [metrics[genome_id]]
        for repetition in range(1, max(1, repeats)):
            if truncated:
                break
            result = await evaluator.evaluate(
                by_id[genome_id], subsets[rungs[-1]], repetition=repetition
            )
            item_evals += result.item_evals
            truncated = truncated or result.budget_truncated
            values.append(result.metrics)
        samples[genome_id] = values
        if genome_id in metrics:
            metrics[genome_id] = mean_metrics(values)

    best = select_best(samples, sla, weights)
    return AshaResult(
        best=best,
        survivors=tuple(final_ids),
        metrics=metrics,
        rungs=tuple(outcomes),
        item_evals=item_evals,
        truncated=truncated,
        failures=failures,
    )


__all__ = ["DEFAULT_RUNGS", "AshaResult", "RungOutcome", "run_asha", "rung_subsets", "select_best"]
