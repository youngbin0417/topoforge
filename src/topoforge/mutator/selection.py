"""Selection, elitism and dedupe (SPEC §5.6).

These helpers are generic over the candidate type so the mutator layer stays free of the
evaluation types: the caller supplies the fitness accessor.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Sequence
from typing import TypeVar

from ..ir import TopologyGenome

T = TypeVar("T")


def tournament[T](
    candidates: Sequence[T], *, key: Callable[[T], float], k: int, rng: random.Random
) -> T:
    """Pick the fittest of ``k`` drawn without replacement (k is clamped to the size)."""
    if not candidates:
        raise ValueError("tournament needs at least one candidate")
    size = min(max(1, k), len(candidates))
    drawn = rng.sample(range(len(candidates)), size)
    return max((candidates[index] for index in drawn), key=key)


def dedupe(genomes: Iterable[TopologyGenome]) -> list[TopologyGenome]:
    """Keep the first genome per ``content_hash`` — identical structures are never re-evaluated."""
    seen: set[str] = set()
    out: list[TopologyGenome] = []
    for genome in genomes:
        digest = genome.content_hash()
        if digest in seen:
            continue
        seen.add(digest)
        out.append(genome)
    return out


def elitism[T](candidates: Sequence[T], *, key: Callable[[T], float], count: int) -> list[T]:
    """The ``count`` best candidates, ties broken by insertion order."""
    ordered = sorted(enumerate(candidates), key=lambda pair: (-key(pair[1]), pair[0]))
    return [candidate for _, candidate in ordered[: max(0, count)]]


__all__ = ["dedupe", "elitism", "tournament"]
