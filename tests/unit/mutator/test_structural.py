"""Structural operators: they mutate, they validate, and they know when to say no (SPEC §5.3)."""

from __future__ import annotations

import random

from topoforge.ir import Diagnostic, LLMNode, TopologyGenome, validate_graph
from topoforge.mutator import (
    STRUCTURAL_MUTATIONS,
    InsertVerifier,
    MutationContext,
    Parallelize,
    Prune,
    TierSwap,
    apply_operator,
)
from topoforge.seeds import seed_naive, seed_parallel, seed_verified


def _errors(genome: TopologyGenome) -> list[Diagnostic]:
    return [item for item in validate_graph(genome.graph) if item.severity == "error"]


def _apply(operator: object, genome: TopologyGenome, seed: int = 1) -> TopologyGenome | None:
    attempt = apply_operator(operator, genome, random.Random(seed), MutationContext())  # type: ignore[arg-type]
    return attempt.genome


def test_insert_verifier_adds_a_schema_rule_and_keeps_outputs() -> None:
    child = _apply(InsertVerifier(), seed_verified())
    assert child is not None
    assert _errors(child) == []
    added = [node for node in child.graph.nodes.values() if node.kind == "verifier"]
    assert len(added) == 2
    new_verifier = next(node for node in added if node.id != "check")
    rule_kinds = {rule.kind for rule in new_verifier.rules}  # type: ignore[union-attr]
    assert rule_kinds == {"json_schema", "required_fields"}
    assert child.graph.outputs == seed_verified().graph.outputs
    assert child.lineage.generation == 1
    assert child.lineage.parents == (seed_verified().genome_id,)
    assert child.lineage.operators[-1].startswith("S-1.insert_verifier:")
    assert child.genome_id != seed_verified().genome_id


def test_insert_verifier_needs_a_structured_output_edge() -> None:
    assert _apply(InsertVerifier(), seed_naive()) is None


def test_parallelize_builds_a_voted_panel() -> None:
    child = _apply(Parallelize(), seed_verified(), seed=3)
    assert child is not None
    assert _errors(child) == []
    fanouts = [node for node in child.graph.nodes.values() if node.kind == "fanout"]
    joins = [node for node in child.graph.nodes.values() if node.kind == "join"]
    assert len(fanouts) == len(joins) == 1
    fanout, join = fanouts[0], joins[0]
    assert 2 <= fanout.branches <= 3  # type: ignore[union-attr]
    assert len(fanout.variants) == fanout.branches  # type: ignore[union-attr]
    assert join.arity == fanout.branches  # type: ignore[union-attr]
    assert join.mode == "vote"  # type: ignore[union-attr]
    # The seed's entry has no inbound edge, so the fanout becomes the new entry and the request
    # schema moves onto its ``in`` port; the graph output is untouched.
    assert child.graph.entry == fanout.id  # type: ignore[union-attr]
    assert set(fanout.inputs) == {"in"}  # type: ignore[union-attr]
    assert child.graph.outputs["final"].node == "check"


def test_parallelize_makes_a_second_llm_copy_with_the_same_schema() -> None:
    child = _apply(Parallelize(), seed_verified(), seed=3)
    assert child is not None
    models = [node for node in child.graph.nodes.values() if isinstance(node, LLMNode)]
    assert len(models) >= 2
    schemas = {
        node.output_schema.model_dump_json() if node.output_schema else "" for node in models
    }
    assert len(schemas) == 1


def test_prune_removes_a_redundant_verifier_chain() -> None:
    once = _apply(InsertVerifier(), seed_verified(), seed=1)
    assert once is not None
    twice = _apply(InsertVerifier(), once, seed=1)
    assert twice is not None
    assert len(twice.graph.nodes) == 4
    pruned = _apply(Prune(), twice, seed=2)
    assert pruned is not None
    assert len(pruned.graph.nodes) == 3
    assert _errors(pruned) == []
    assert pruned.lineage.operators[-1].startswith("S-3.prune:")


def test_prune_returns_none_when_every_node_feeds_an_output() -> None:
    assert _apply(Prune(), seed_verified()) is None


def test_tier_swap_moves_one_rung_and_records_it() -> None:
    genome = seed_verified()
    child = _apply(TierSwap(), genome, seed=5)
    assert child is not None
    before = genome.graph.nodes["extract"]
    after = child.graph.nodes["extract"]
    assert isinstance(before, LLMNode) and isinstance(after, LLMNode)
    assert after.tier != before.tier
    assert child.lineage.operators[-1] == f"S-4.tier_swap:extract:{after.tier}"


def test_tier_swap_never_creates_a_nano_node_with_structured_output() -> None:
    """Nano tiers cannot carry a schema; the operator must decline, not emit an invalid node."""
    genome = seed_verified()
    small = genome.model_copy(
        update={
            "graph": genome.graph.model_copy(
                update={
                    "nodes": {
                        **genome.graph.nodes,
                        "extract": genome.graph.nodes["extract"].model_copy(
                            update={"tier": "small"}
                        ),
                    }
                }
            )
        }
    ).with_id()
    for seed in range(12):
        child = _apply(TierSwap(), small, seed=seed)
        if child is None:
            continue
        node = child.graph.nodes["extract"]
        assert isinstance(node, LLMNode)
        assert node.tier != "nano"


def test_every_structural_operator_keeps_the_lineage_of_its_parent() -> None:
    genome = seed_parallel()
    for operator in STRUCTURAL_MUTATIONS:
        attempt = apply_operator(operator, genome, random.Random(11), MutationContext())
        if attempt.genome is None:
            continue
        assert attempt.genome.lineage.generation == genome.lineage.generation + 1
        assert attempt.genome.lineage.parents == (genome.genome_id,)
        assert attempt.genome.genome_id == attempt.genome.with_id().genome_id


def test_the_invariance_gate_rejects_an_invalid_candidate_with_codes() -> None:
    """A candidate that breaks the graph never leaves the mutator, and it says why (AC-2.2)."""

    class BreaksOutputs:
        name = "X-1.break_outputs"

        def __call__(
            self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
        ) -> TopologyGenome:
            graph = genome.graph.model_copy(update={"outputs": {}})
            return genome.model_copy(update={"graph": graph})

    attempt = apply_operator(BreaksOutputs(), seed_verified(), random.Random(0), MutationContext())
    assert attempt.genome is None
    assert attempt.reason == "invalid_graph"
    assert "V-12" in attempt.error_codes()


def test_the_invariance_gate_rejects_a_candidate_over_max_nodes() -> None:
    child = _apply(Parallelize(), seed_verified(), seed=3)
    assert child is not None
    attempt = apply_operator(
        Parallelize(), child, random.Random(3), MutationContext(max_nodes=len(child.graph.nodes))
    )
    assert attempt.genome is None
    assert attempt.reason == "max_nodes"
