"""AC-2.3: ASHA spends at most 45% of a full sweep and still finds the same best genome.

Runs at the SPEC's own shape — 120-item dev split, 18 candidates, rungs 0.1/0.3/1.0, eta 3,
k_min 20 — and repeats for five seeds. The provider is the scripted test double
(``tests/scripted.py``), which gives the candidates a deterministic ranking so the scheduler can
be judged on *which* genome it keeps, not just on how many items it ran. Every number it
produces is fixture-labelled.
"""

from __future__ import annotations

import random

import pytest

from tests.scripted import ScriptedProvider
from topoforge.benchmarks.common.protocol import Item
from topoforge.benchmarks.track_a.scoring import TRACK_A
from topoforge.eval.dataset import load_dataset
from topoforge.eval.metrics import FitnessWeights, SlaSpec, fitness
from topoforge.eval.runner import Evaluator
from topoforge.eval.scheduler import run_asha, rung_subsets
from topoforge.ir import TopologyGenome
from topoforge.mutator import STRUCTURAL_MUTATIONS, MutationContext, apply_operator
from topoforge.seeds import build_seeds

BUDGET_SHARE = 0.45
CANDIDATES = 18


def _candidates(count: int = CANDIDATES) -> list[TopologyGenome]:
    rng = random.Random(5)
    ctx = MutationContext()
    population = list(build_seeds("a"))
    seen = {genome.content_hash() for genome in population}
    while len(population) < count:
        parent = population[rng.randrange(len(population))]
        operator = STRUCTURAL_MUTATIONS[rng.randrange(len(STRUCTURAL_MUTATIONS))]
        attempt = apply_operator(operator, parent, rng, ctx)
        if attempt.genome is None:
            continue
        digest = attempt.genome.content_hash()
        if digest in seen:
            continue
        seen.add(digest)
        population.append(attempt.genome)
    return population


def _evaluator(provider: ScriptedProvider) -> Evaluator:
    return Evaluator(
        provider=provider,
        track=TRACK_A,
        sla=SlaSpec(),
        concurrency=8,
        deadline_ms=10_000,
    )


@pytest.fixture(scope="module")
def dev_items() -> list[Item]:
    return list(load_dataset("dev"))


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
async def test_asha_finds_the_full_sweep_best_within_budget(
    seed: int, dev_items: list[Item]
) -> None:
    candidates = _candidates()
    provider = ScriptedProvider(dev_items)
    sla, weights = SlaSpec(), FitnessWeights()

    full = _evaluator(provider)
    baseline: dict[str, float] = {}
    full_evals = 0
    for genome in candidates:
        result = await full.evaluate(genome, dev_items)
        baseline[genome.genome_id] = fitness(result.metrics, sla, weights)
        full_evals += result.item_evals
    best_of_sweep = max(baseline, key=lambda genome_id: (baseline[genome_id], genome_id))

    asha = await run_asha(
        candidates,
        dev_items,
        _evaluator(provider),
        sla=sla,
        weights=weights,
        rungs=(0.1, 0.3, 1.0),
        eta=3,
        k_min=20,
        seed=seed,
        finalists=3,
        repeats=1,
    )

    assert asha.best == best_of_sweep
    assert asha.item_evals <= BUDGET_SHARE * full_evals, (
        f"{asha.item_evals} of {full_evals} item evals is more than {BUDGET_SHARE:.0%}"
    )
    assert asha.truncated is False
    # The rung ladder halves the field twice (18 -> 6 -> 2), so the final rung scores 2.
    assert [len(outcome.survivors) for outcome in asha.rungs] == [6, 2, 2]
    assert [outcome.subset_size for outcome in asha.rungs] == [20, 36, 120]


def test_rung_subsets_are_paired_and_ordered(small_items: list[Item]) -> None:
    subsets = rung_subsets(small_items, (0.1, 0.3, 1.0), k_min=4, seed=11)
    first = [item.item_id for item in subsets[0.1]]
    again = [
        item.item_id for item in rung_subsets(small_items, (0.1, 0.3, 1.0), k_min=4, seed=11)[0.1]
    ]
    assert first == again
    assert first == sorted(first)
    assert len(subsets[1.0]) == len(small_items)
    assert set(first) <= {item.item_id for item in small_items}
    assert len(first) == 4  # k_min wins over 10% of 30


def test_rung_subsets_need_items() -> None:
    with pytest.raises(ValueError):
        rung_subsets([], (0.1, 1.0), k_min=4, seed=0)
