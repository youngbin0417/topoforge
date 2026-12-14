"""Mutation protocol, context, and the gate every candidate passes (SPEC §5.3, §5.5).

A mutator turns one genome into another. It never evaluates, never writes files and never
touches a provider: those live in ``eval``. Every candidate it hands back has passed
``validate_graph`` with zero errors and carries a fresh content hash plus a lineage entry,
so a broken genome can never reach evaluation (AGENTS §8).

``None`` means "precondition not met". The operators do not raise: the one exception they can
provoke is a pydantic ``ValidationError`` while building a node (for example a nano-tier LLM
with a schema), which ``apply_operator`` turns into a rejected attempt.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from pydantic import ValidationError

from ..ir import Diagnostic, Graph, TopologyGenome, TopoType, validate_graph
from ..ir.genome import Lineage
from .reflection import ReflectionEvidence

MAX_OPERATORS_KEPT = 16


@dataclass(frozen=True)
class MutationContext:
    """What an operator may consult besides the genome itself.

    ``evidence`` is the previous generation's failure digest and ``reflection_hints`` holds
    corrections a real provider proposed for a failure class (empty under ``fixture``). An
    operator with no evidence returns ``None``: a prompt change without a failure behind it is
    random search, and ``S`` operators already do that (SPEC §5.4).
    """

    tools: Mapping[str, tuple[TopoType, TopoType]] = field(default_factory=dict)
    max_nodes: int = 12
    max_prompt_growth: float = 0.2
    evidence: ReflectionEvidence | None = None
    reflection_hints: Mapping[str, str] = field(default_factory=dict)


@runtime_checkable
class Mutation(Protocol):
    """One structural change: genome → genome, or ``None``."""

    name: str

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None: ...


@runtime_checkable
class Crossover(Protocol):
    """One recombination of two parents, or ``None`` when no legal cut point exists."""

    name: str

    def __call__(
        self,
        left: TopologyGenome,
        right: TopologyGenome,
        rng: random.Random,
        ctx: MutationContext,
    ) -> TopologyGenome | None: ...


@dataclass(frozen=True)
class MutationAttempt:
    """The outcome of one application, accepted or not, with the reason it was dropped."""

    operator: str
    genome: TopologyGenome | None
    diagnostics: tuple[Diagnostic, ...] = ()
    reason: str = ""

    @property
    def accepted(self) -> bool:
        return self.genome is not None

    def error_codes(self) -> tuple[str, ...]:
        return tuple(
            diagnostic.code for diagnostic in self.diagnostics if diagnostic.severity == "error"
        )


def stamp(child: TopologyGenome, operator: str) -> TopologyGenome:
    """Record the operator in the lineage and recompute the content hash.

    ``child`` still carries its parent's ``genome_id`` (operators copy the genome and replace
    the graph), so the parent link is derived rather than passed in.
    """
    parent = child.genome_id
    kept = child.lineage.operators[-(MAX_OPERATORS_KEPT - 1) :] if MAX_OPERATORS_KEPT > 1 else ()
    lineage = Lineage(
        generation=child.lineage.generation + 1,
        parents=(parent,) if parent else (),
        operators=(*kept, operator),
    )
    return child.model_copy(update={"lineage": lineage}).with_id()


def fresh_id(graph: Graph, base: str) -> str:
    """A node id that does not collide, derived from ``base`` (deterministic, no rng)."""
    taken = set(graph.nodes)
    if base not in taken:
        return base
    index = 2
    while f"{base}_{index}" in taken:
        index += 1
    return f"{base}_{index}"


def rebuild(
    graph: Graph,
    *,
    nodes: Mapping[str, object] | None = None,
    edges: Sequence[object] | None = None,
    entry: str | None = None,
) -> Graph:
    """Rebuild a ``Graph`` through pydantic validation instead of ``model_copy(update=...)``."""
    return Graph.model_validate(
        {
            "nodes": graph.nodes if nodes is None else nodes,
            "edges": graph.edges if edges is None else edges,
            "entry": graph.entry if entry is None else entry,
            "outputs": graph.outputs,
            "max_loop_iterations": graph.max_loop_iterations,
        }
    )


def _finalize(operator: str, candidate: TopologyGenome, ctx: MutationContext) -> MutationAttempt:
    if len(candidate.graph.nodes) > ctx.max_nodes:
        return MutationAttempt(operator, None, reason="max_nodes")
    diagnostics = tuple(validate_graph(candidate.graph, tools=dict(ctx.tools)))
    if any(diagnostic.severity == "error" for diagnostic in diagnostics):
        return MutationAttempt(operator, None, diagnostics, reason="invalid_graph")
    return MutationAttempt(operator, candidate)


def apply_operator(
    operator: Mutation,
    genome: TopologyGenome,
    rng: random.Random,
    ctx: MutationContext,
) -> MutationAttempt:
    """Run one operator and gate its result through ``validate_graph``."""
    try:
        candidate = operator(genome, rng, ctx)
    except ValidationError:
        return MutationAttempt(operator.name, None, reason="invalid_node")
    if candidate is None:
        return MutationAttempt(operator.name, None, reason="not_applicable")
    return _finalize(operator.name, candidate, ctx)


def apply_crossover(
    operator: Crossover,
    left: TopologyGenome,
    right: TopologyGenome,
    rng: random.Random,
    ctx: MutationContext,
) -> MutationAttempt:
    """Run one crossover operator under the same invariance gate as a mutation."""
    try:
        candidate = operator(left, right, rng, ctx)
    except ValidationError:
        return MutationAttempt(operator.name, None, reason="invalid_node")
    if candidate is None:
        return MutationAttempt(operator.name, None, reason="not_applicable")
    return _finalize(operator.name, candidate, ctx)


__all__ = [
    "Crossover",
    "Mutation",
    "MutationAttempt",
    "MutationContext",
    "apply_crossover",
    "apply_operator",
    "fresh_id",
    "rebuild",
    "stamp",
]
