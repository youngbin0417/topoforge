"""Structural operators: they mutate, they validate, and they know when to say no (SPEC §5.3)."""

from __future__ import annotations

import random

from topoforge.benchmarks.track_a.schema import LOAN_EXTRACTION as TRACK_A_LOAN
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
from topoforge.seeds import build_seeds, seed_naive, seed_parallel, seed_verified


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


# --- Phase 3: branch merge, S-5 and S-7 --------------------------------------------------------


def test_early_exit_splits_short_and_long_inputs_through_a_merge_join() -> None:
    from topoforge.mutator.structural import EarlyExit

    genome = seed_verified()
    mutated = EarlyExit()(genome, random.Random(0), MutationContext())
    assert mutated is not None
    graph = mutated.graph
    assert graph.entry == "route"
    router = graph.nodes["route"]
    assert router.kind == "router"
    assert [branch.branch_id for branch in router.branches] == ["short", "full"]  # type: ignore[union-attr]
    cheap = graph.nodes["extract_cheap"]
    assert cheap.tier == "small"  # type: ignore[union-attr]
    assert graph.nodes["extract"].tier == "medium"  # type: ignore[union-attr]
    merge = graph.nodes["extract_merge"]
    assert merge.kind == "join" and merge.mode == "merge"  # type: ignore[union-attr]
    assert mutated.lineage.operators[-1] == "S-5.early_exit:route:small"
    assert [d for d in validate_graph(graph) if d.severity == "error"] == []


def test_early_exit_needs_a_medium_or_larger_entry_model() -> None:
    from topoforge.mutator.structural import EarlyExit

    assert EarlyExit()(seed_naive(), random.Random(0), MutationContext()) is None
    for track in ("b",):
        for genome in build_seeds(track):
            node = genome.graph.nodes[genome.graph.entry]
            if getattr(node, "tier", None) in ("medium", "large"):
                continue
            assert EarlyExit()(genome, random.Random(0), MutationContext()) is None


def test_decompose_splits_the_fields_into_two_nodes_and_a_merge() -> None:
    from topoforge.mutator.structural import Decompose

    mutated = Decompose()(seed_verified(), random.Random(2), MutationContext())
    assert mutated is not None
    graph = mutated.graph
    assert graph.entry == "split"
    assert graph.nodes["split"].kind == "fanout"  # type: ignore[union-attr]
    halves = [graph.nodes[node_id] for node_id in ("extract_a", "extract_b")]
    fields_a = set(halves[0].output_schema.fields)  # type: ignore[union-attr]
    fields_b = set(halves[1].output_schema.fields)  # type: ignore[union-attr]
    assert fields_a and fields_b and not fields_a & fields_b
    assert mutated.lineage.operators[-1] == "S-7.decompose:extract->extract_merge"
    assert [d for d in validate_graph(graph) if d.severity == "error"] == []


def test_decompose_needs_a_consumer_that_accepts_any() -> None:
    from topoforge.mutator.structural import Decompose

    genome = seed_verified()
    # A verifier with a narrower input type is not a legal merge target (half schemas are not
    # assignable to the full schema), so the operator declines instead of widening silently.
    check = genome.graph.nodes["check"]
    narrowed = check.model_copy(update={"inputs": {"in": TRACK_A_LOAN}})
    graph = genome.graph.model_copy(
        update={"nodes": {"extract": genome.graph.nodes["extract"], "check": narrowed}}
    )
    assert (
        Decompose()(genome.model_copy(update={"graph": graph}), random.Random(2), MutationContext())
        is None
    )
