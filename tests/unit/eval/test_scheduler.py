"""The rung cut ranks on accumulated evidence, never on ``genome_id`` alone.

SPEC §5.8 gives a rung one job: drop the candidates the measured items cannot separate. With a
candidate pool of near-tied mutants (Phase 3's S-1..S-5/S-7) first rung leaves sixteen
candidates on exactly the same pass_rate, and ranking those on the current subset alone sorted
them by ``genome_id`` — a content hash — so the best genome was dropped by hash order rather
than by evidence (``docs/phase3-verification.md`` §3.8).

These tests pin the two properties that fixed it:
  * a candidate is ranked on every item it has been measured on in the run, not the last subset;
  * no rung cuts below ``finalists``, so the final comparison is the size SPEC promises.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from tests.scripted import ScriptedProvider
from topoforge.benchmarks.common.protocol import Item
from topoforge.benchmarks.track_a.scoring import TRACK_A
from topoforge.eval.metrics import FitnessWeights, SlaSpec, fitness
from topoforge.eval.results import ItemResult
from topoforge.eval.runner import EvaluationResult, Evaluator, aggregate
from topoforge.eval.scheduler import run_asha, rung_subsets
from topoforge.ir import TopologyGenome
from topoforge.seeds import seed_naive, seed_parallel, seed_verified


class _PlannedEvaluator:
    """An evaluator whose pass pattern per (genome, item) is written down instead of modelled.

    Metrics come from the real ``aggregate``, so the numbers the scheduler ranks are the numbers
    it would see in a run. ``plan[genome_id][item_id]`` says whether that item passes.
    """

    guard: None = None

    def __init__(self, plan: dict[str, dict[str, bool]]) -> None:
        self.plan = plan

    async def evaluate(
        self,
        genome: TopologyGenome,
        items: Sequence[Item],
        *,
        repetition: int = 0,
        record_outputs: bool = False,
    ) -> EvaluationResult:
        marks = self.plan[genome.genome_id]
        results = tuple(
            ItemResult(
                item_id=item.item_id,
                passed=marks[item.item_id],
                score=1.0 if marks[item.item_id] else 0.0,
                latency_ms=1.0,
                planner_overhead_ms=0.0,
                cost_usd=0.0,
                tokens_in=0,
                tokens_out=0,
                schema_violation=False,
                status="ok",
                failure_class="unclassified",
            )
            for item in items
        )
        return EvaluationResult(
            genome_id=genome.genome_id,
            metrics=aggregate(results, provider_mode="fixture"),
            items=results,
            item_evals=len(results),
        )


class _StubProvider:
    name = "stub"
    mode = "fixture"

    async def chat(self, request: Any) -> Any:  # pragma: no cover - never reached
        raise AssertionError("the planned evaluator does not call a provider")

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


def _evaluator(provider: ScriptedProvider) -> Evaluator:
    return Evaluator(
        provider=provider,
        track=TRACK_A,
        sla=SlaSpec(),
        concurrency=4,
        deadline_ms=10_000,
    )


async def test_a_rung_survivor_keeps_every_item_it_has_seen(small_items: list[Item]) -> None:
    """The final rung's metrics cover the full split, and no rung ranks on a shrinking set.

    Rung subsets are independent draws, so what a survivor has been measured on grows from rung
    to rung. Ranking on that union is what stops an exact tie on 20 items from deciding the run.
    """
    provider = ScriptedProvider(small_items)
    asha = await run_asha(
        [seed_naive(), seed_parallel(), seed_verified()],
        small_items,
        _evaluator(provider),
        sla=SlaSpec(),
        weights=FitnessWeights(),
        rungs=(0.1, 0.3, 1.0),
        eta=3,
        k_min=4,
        seed=3,
        finalists=2,
        repeats=1,
    )

    assert asha.best is not None
    assert asha.truncated is False
    sizes = [outcome.subset_size for outcome in asha.rungs]
    assert sizes == sorted(sizes), "a later rung must not measure fewer items than an earlier one"
    # The ranking sees the union of everything a survivor has been measured on, so the evidence
    # a rung ranks on is at least that rung's own subset.
    assert all(outcome.evidence_size >= outcome.subset_size for outcome in asha.rungs)
    # Every survivor's metrics carry n_items, and the finalists were measured on the full split.
    assert asha.metrics[asha.best].n_items == sizes[-1]


async def test_the_last_rung_compares_at_least_finalists_candidates(
    small_items: list[Item],
) -> None:
    """`finalists` is the size of the final comparison, not an upper bound on it.

    A 6-candidate run with η=3 would cut 6 → 2 → 2, so a configured ``finalists=3`` could never
    be reached and SPEC §5.8's three-way CI comparison silently degraded to a two-way one.
    """
    provider = ScriptedProvider(small_items)
    asha = await run_asha(
        [seed_naive(), seed_parallel(), seed_verified()],
        small_items,
        _evaluator(provider),
        sla=SlaSpec(),
        weights=FitnessWeights(),
        rungs=(0.1, 0.3, 1.0),
        eta=3,
        k_min=4,
        seed=2,
        finalists=3,
        repeats=1,
    )

    assert len(asha.survivors) == 3
    assert all(len(outcome.survivors) >= 3 for outcome in asha.rungs)


async def test_the_cut_uses_the_union_not_the_current_subset(small_items: list[Item]) -> None:
    """The §3.8 tie, reduced to its mechanics.

    Four candidates; the first rung measures 4 items and the second 9. ``steady`` passes every
    early item and 8 of the late ones; ``spiky`` passes 1 early item and every late one:

    * on the second rung's subset alone ``spiky`` scores 9/9 against ``steady``'s 8/9, so a cut
      taken on the current subset keeps ``spiky``;
    * on everything the two have been measured on, ``steady`` is 12/13 and ``spiky`` is 10/13 —
      the right answer.

    The run must return ``steady``. The first two assertions pin that the scenario really does
    invert, so the test cannot pass for the wrong reason.
    """
    rungs = (0.1, 0.3, 1.0)
    subsets = rung_subsets(small_items, rungs, k_min=4, seed=7)
    early = [item.item_id for item in subsets[0.1]]
    late = [item.item_id for item in subsets[0.3]]
    assert not set(early) <= set(late)
    late_only = [item_id for item_id in late if item_id not in set(early)]
    assert len(late_only) >= 2

    steady, spiky, weak_a, weak_b = (
        seed_naive(),
        seed_parallel(),
        seed_verified(),
        seed_naive().model_copy(update={"genome_id": "g_weak_b"}),
    )
    passes = {
        steady.genome_id: set(early) | set(late_only[:-1]),  # 4 early + 8 late
        spiky.genome_id: {early[0]} | set(late_only),  # 1 early + 9 late
        weak_a.genome_id: set(),
        weak_b.genome_id: set(),
    }
    plan = {
        genome_id: {item.item_id: item.item_id in winners for item in small_items}
        for genome_id, winners in passes.items()
    }

    def score(genome_id: str, item_ids: list[str]) -> float:
        """Fitness of one planned candidate over exactly `item_ids`."""
        rows = [
            ItemResult(
                item_id=item_id,
                passed=plan[genome_id][item_id],
                score=1.0 if plan[genome_id][item_id] else 0.0,
                latency_ms=1.0,
                planner_overhead_ms=0.0,
                cost_usd=0.0,
                tokens_in=0,
                tokens_out=0,
                schema_violation=False,
                status="ok",
                failure_class="unclassified",
            )
            for item_id in item_ids
        ]
        return fitness(aggregate(rows, provider_mode="fixture"), SlaSpec(), FitnessWeights())

    # The scenario inverts: the subset alone prefers `spiky`, the union prefers `steady`.
    assert score(spiky.genome_id, late_only) > score(steady.genome_id, late_only)
    assert score(steady.genome_id, early + late_only) > score(spiky.genome_id, early + late_only)

    asha = await run_asha(
        [steady, spiky, weak_a, weak_b],
        small_items,
        _PlannedEvaluator(plan),  # type: ignore[arg-type]
        sla=SlaSpec(),
        weights=FitnessWeights(),
        rungs=rungs,
        eta=2,
        k_min=4,
        seed=7,
        finalists=1,
        repeats=1,
    )

    assert asha.truncated is False
    assert asha.best == steady.genome_id, "the cut must not prefer the last-subset winner"
