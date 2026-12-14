"""AC-2.3: ASHA spends at most 45% of a full sweep and still finds the same best genome.

Runs at the SPEC's own shape — 120-item dev split, 18 candidates, rungs 0.1/0.3/1.0, eta 3,
k_min 20 — and repeats for five seeds, on both candidate pools the repository ships:

* ``phase2`` — S-1..S-4, the pool AC-2.3 was written against.
* ``phase3`` — S-1..S-5 and S-7, the full structural pool. Its mutants are near-tied: the best
  candidate differs from 15 rivals on 0-3 of the 120 dev items, so a 20-item first rung
  cannot separate them. That is where the scheduler used to drop the best genome by hash order
  (``docs/phase3-verification.md`` §3.8), and it is the pool this test guards now.

The provider is the scripted test double (``tests/scripted.py``), which gives the candidates a
deterministic ranking so the scheduler can be judged on *which* genome it keeps, not just on how
many items it ran. Every number it produces is fixture-labelled.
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
from topoforge.mutator import (
    InsertVerifier,
    MutationContext,
    Parallelize,
    Prune,
    TierSwap,
    apply_operator,
)
from topoforge.mutator.structural import Decompose, EarlyExit
from topoforge.seeds import seed_naive, seed_parallel, seed_verified

BUDGET_SHARE = 0.45
CANDIDATES = 18
# The operator pools are pinned: AC-2.3 is a claim about the scheduler, and the candidate set is
# the experiment. `phase2` is the pool the AC was written against; `phase3` is the full
# structural pool, whose mutants are near-tied and therefore the harder case.
PHASE2_OPERATORS = (InsertVerifier(), Parallelize(), Prune(), TierSwap())
PHASE3_OPERATORS = (*PHASE2_OPERATORS, EarlyExit(), Decompose())
OPERATOR_POOLS = {"phase2": PHASE2_OPERATORS, "phase3": PHASE3_OPERATORS}


def _candidates(
    count: int = CANDIDATES,
    operators: tuple[object, ...] = PHASE2_OPERATORS,
) -> list[TopologyGenome]:
    """Three seeds plus mutants from `operators`.

    ``seed:router`` is deliberately left out: AC-2.3 is a claim about the scheduler, and the
    candidate set is the experiment. The router seed is covered by ``tests/unit/test_seeds.py``
    and the bench tests.
    """
    rng = random.Random(5)
    ctx = MutationContext()
    population = [seed_naive(), seed_parallel(), seed_verified()]
    seen = {genome.content_hash() for genome in population}
    while len(population) < count:
        parent = population[rng.randrange(len(population))]
        operator = operators[rng.randrange(len(operators))]
        attempt = apply_operator(operator, parent, rng, ctx)  # type: ignore[arg-type]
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


@pytest.mark.parametrize("pool", sorted(OPERATOR_POOLS))
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
async def test_asha_finds_the_full_sweep_best_within_budget(
    pool: str, seed: int, dev_items: list[Item]
) -> None:
    candidates = _candidates(operators=OPERATOR_POOLS[pool])
    provider = ScriptedProvider(dev_items)
    sla, weights = SlaSpec(), FitnessWeights()

    full = _evaluator(provider)
    baseline: dict[str, float] = {}
    full_evals = 0
    for genome in candidates:
        result = await full.evaluate(genome, dev_items)
        baseline[genome.genome_id] = fitness(result.metrics, sla, weights)
        full_evals += result.item_evals
    best_fitness = max(baseline.values())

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

    # Same *best fitness*, not necessarily the same genome id: SPEC §5.8 breaks a tie with cost,
    # then p95, so two genomes that reach the same pass_rate legitimately swap places.
    assert asha.best is not None
    assert baseline[asha.best] == pytest.approx(best_fitness)
    assert asha.item_evals <= BUDGET_SHARE * full_evals, (
        f"{asha.item_evals} of {full_evals} item evals is more than {BUDGET_SHARE:.0%}"
    )
    assert asha.truncated is False
    # 18 candidates, η=3: the first cut halves to 6, the second would give 2 — but every rung
    # keeps at least `finalists` (3), so the last rung still compares three candidates instead
    # of deciding the run on the 20/36-item subsets. 18*20 + 6*36 + 3*120 = 936 = 43.3%.
    assert [len(outcome.survivors) for outcome in asha.rungs] == [6, 3, 3]
    assert [outcome.subset_size for outcome in asha.rungs] == [20, 36, 120]


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
async def test_asha_ranks_on_accumulated_evidence(seed: int, dev_items: list[Item]) -> None:
    """A rung's cut must not discard what earlier rungs already paid for.

    Each survivor is ranked on every item it has been measured on so far. With the Phase 3 pool
    sixteen candidates tie exactly on the first 20-item subset, so ranking on that subset alone
    dropped the best genome by ``genome_id`` — a content hash order, not evidence.
    """
    candidates = _candidates(operators=PHASE3_OPERATORS)
    asha = await run_asha(
        candidates,
        dev_items,
        _evaluator(ScriptedProvider(dev_items)),
        sla=SlaSpec(),
        weights=FitnessWeights(),
        rungs=(0.1, 0.3, 1.0),
        eta=3,
        k_min=20,
        seed=seed,
        finalists=3,
        repeats=1,
    )

    assert asha.truncated is False
    assert len(asha.rungs) == 3
    assert all(outcome.executed >= len(outcome.survivors) for outcome in asha.rungs)


async def test_asha_keeps_the_finalists_count_alive_at_every_rung(
    dev_items: list[Item],
) -> None:
    """`finalists` is the size of the final comparison, so no earlier rung may cut below it.

    Before the floor an 18-candidate run went 18 → 6 → 2: only two candidates reached the full
    split, so SPEC §5.8's three-way comparison (repeats, mean ± 95% CI, cost → p95 tie rule)
    never ran and the configured ``finalists=3`` was silently unreachable.
    """
    asha = await run_asha(
        _candidates(),
        dev_items,
        _evaluator(ScriptedProvider(dev_items)),
        sla=SlaSpec(),
        weights=FitnessWeights(),
        rungs=(0.1, 0.3, 1.0),
        eta=3,
        k_min=20,
        seed=1,
        finalists=3,
        repeats=1,
    )
    assert all(len(outcome.survivors) >= 3 for outcome in asha.rungs)
    assert len(asha.survivors) == 3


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
