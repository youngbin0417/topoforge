"""Mutation: genome → genome, plus selection. Never evaluates and never writes files."""

from __future__ import annotations

from .base import (
    Crossover,
    Mutation,
    MutationAttempt,
    MutationContext,
    apply_crossover,
    apply_operator,
    fresh_id,
    stamp,
)
from .crossover import CROSSOVERS, Cluster, SubtreeSwap, clusters
from .selection import dedupe, elitism, tournament
from .structural import STRUCTURAL_MUTATIONS, InsertVerifier, Parallelize, Prune, TierSwap

__all__ = [
    "CROSSOVERS",
    "STRUCTURAL_MUTATIONS",
    "Cluster",
    "Crossover",
    "InsertVerifier",
    "Mutation",
    "MutationAttempt",
    "MutationContext",
    "Parallelize",
    "Prune",
    "SubtreeSwap",
    "TierSwap",
    "apply_crossover",
    "apply_operator",
    "clusters",
    "dedupe",
    "elitism",
    "fresh_id",
    "stamp",
    "tournament",
]
