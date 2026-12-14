"""AC-2.1 and AC-2.2: 1,000 applications, no exception, discard rate below half, and every
rejected candidate explains itself with a diagnostic code or a stated reason."""

from __future__ import annotations

import collections
import random

import pytest

from topoforge.ir import validate_graph
from topoforge.mutator import (
    CROSSOVERS,
    STRUCTURAL_MUTATIONS,
    MutationContext,
    apply_crossover,
    apply_operator,
)
from topoforge.seeds import build_seeds

APPLICATIONS = 1_000
MAX_POPULATION = 40


def test_a_thousand_mutations_never_raise_and_discard_less_than_half() -> None:
    ctx = MutationContext()
    rng = random.Random(2026)
    seeds = build_seeds("a")
    population = list(seeds)
    accepted = 0
    reasons: collections.Counter[str] = collections.Counter()
    codes: collections.Counter[str] = collections.Counter()
    rejected_without_reason: list[str] = []

    for _ in range(APPLICATIONS):
        parent = population[rng.randrange(len(population))]
        if rng.random() < 0.75:
            operator = STRUCTURAL_MUTATIONS[rng.randrange(len(STRUCTURAL_MUTATIONS))]
            attempt = apply_operator(operator, parent, rng, ctx)
        else:
            partner = population[rng.randrange(len(population))]
            attempt = apply_crossover(CROSSOVERS[0], parent, partner, rng, ctx)

        if attempt.accepted:
            accepted += 1
            assert attempt.genome is not None
            diagnostics = validate_graph(attempt.genome.graph, tools=dict(ctx.tools))
            assert [d for d in diagnostics if d.severity == "error"] == []
            assert attempt.genome.genome_id == attempt.genome.with_id().genome_id
            population.append(attempt.genome)
            if len(population) > MAX_POPULATION:
                population.pop(0)
        else:
            reasons[attempt.reason] += 1
            for code in attempt.error_codes():
                codes[code] += 1
            if not attempt.reason:
                rejected_without_reason.append(attempt.operator)

    discard_rate = 1 - accepted / APPLICATIONS
    assert discard_rate < 0.5, f"discard rate {discard_rate:.3f} ({reasons})"
    assert rejected_without_reason == []
    # AC-2.2: a rejection is either "not applicable", "too large", or a coded diagnostic.
    assert set(reasons) <= {"not_applicable", "max_nodes", "invalid_graph", "invalid_node"}
    if reasons["invalid_graph"]:
        assert codes, "an invalid graph must arrive with diagnostic codes"


@pytest.mark.parametrize("operator", STRUCTURAL_MUTATIONS)
def test_each_operator_applies_somewhere_in_the_population(operator: object) -> None:
    """An operator that never fires is dead code: prove each one can produce a child."""
    ctx = MutationContext()
    pool = list(build_seeds("a"))
    once = apply_operator(
        next(op for op in STRUCTURAL_MUTATIONS if op.name.startswith("S-1")),
        pool[1],
        random.Random(1),
        ctx,
    )
    assert once.genome is not None
    twice = apply_operator(
        next(op for op in STRUCTURAL_MUTATIONS if op.name.startswith("S-1")),
        once.genome,
        random.Random(1),
        ctx,
    )
    assert twice.genome is not None
    pool.extend([once.genome, twice.genome])
    produced = False
    for genome in pool:
        for attempt_seed in range(10):
            attempt = apply_operator(operator, genome, random.Random(attempt_seed), ctx)  # type: ignore[arg-type]
            if attempt.accepted:
                produced = True
                break
        if produced:
            break
    assert produced, f"{operator} never applied"  # type: ignore[attr-defined]
