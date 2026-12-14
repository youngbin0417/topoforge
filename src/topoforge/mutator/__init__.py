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
from .reflection import FAILURE_CLASSES as REFLECTION_CLASSES
from .reflection import FailureTrace, ReflectionEvidence, TraceSpan
from .reflective import (
    REFLECTIVE_MUTATIONS,
    ContextAugment,
    PromptPatch,
    SchemaRepair,
    StructureRepair,
    scored_llm,
)
from .selection import dedupe, elitism, tournament
from .structural import STRUCTURAL_MUTATIONS, InsertVerifier, Parallelize, Prune, TierSwap

__all__ = [
    "CROSSOVERS",
    "REFLECTION_CLASSES",
    "REFLECTIVE_MUTATIONS",
    "STRUCTURAL_MUTATIONS",
    "Cluster",
    "ContextAugment",
    "Crossover",
    "FailureTrace",
    "InsertVerifier",
    "Mutation",
    "MutationAttempt",
    "MutationContext",
    "Parallelize",
    "PromptPatch",
    "Prune",
    "ReflectionEvidence",
    "SchemaRepair",
    "StructureRepair",
    "SubtreeSwap",
    "TierSwap",
    "TraceSpan",
    "apply_crossover",
    "apply_operator",
    "clusters",
    "dedupe",
    "elitism",
    "fresh_id",
    "scored_llm",
    "stamp",
    "tournament",
]
