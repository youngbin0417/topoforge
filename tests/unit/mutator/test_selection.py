"""Tournament, elitism and dedupe are deterministic (SPEC §5.6, N-12)."""

from __future__ import annotations

import random

import pytest

from topoforge.mutator import dedupe, elitism, tournament
from topoforge.seeds import build_seeds


def test_tournament_picks_the_best_of_the_drawn_set() -> None:
    scored = [("a", 0.1), ("b", 0.9), ("c", 0.5)]
    # sigma over all three: the fittest of {a,b,c} must win whatever is drawn
    for seed in range(20):
        winner = tournament(scored, key=lambda pair: pair[1], k=3, rng=random.Random(seed))
        assert winner == ("b", 0.9)


def test_tournament_needs_a_candidate() -> None:
    with pytest.raises(ValueError):
        tournament([], key=lambda value: value, k=3, rng=random.Random(0))


def test_elitism_keeps_the_top_two_in_order() -> None:
    scored = [("a", 0.2), ("b", 0.9), ("c", 0.4)]
    kept = elitism(scored, key=lambda pair: pair[1], count=2)
    assert kept == [("b", 0.9), ("c", 0.4)]


def test_dedupe_keeps_the_first_genome_per_content_hash() -> None:
    seeds = build_seeds("a")
    again = [genome.with_id() for genome in seeds]
    unique = dedupe([*seeds, *again])
    assert len(unique) == len(seeds)
    assert [genome.genome_id for genome in unique] == [genome.genome_id for genome in seeds]
