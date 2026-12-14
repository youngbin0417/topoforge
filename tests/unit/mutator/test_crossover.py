"""C-1: only same-signature cut points exchange, and the swap keeps the graph valid."""

from __future__ import annotations

import random

from topoforge.ir import LLMNode, TopologyGenome, validate_graph
from topoforge.mutator import (
    InsertVerifier,
    MutationContext,
    SubtreeSwap,
    apply_crossover,
    apply_operator,
    clusters,
)
from topoforge.seeds import seed_naive, seed_parallel, seed_verified


def _twice_verified() -> TopologyGenome:
    once = apply_operator(InsertVerifier(), seed_verified(), random.Random(1), MutationContext())
    assert once.genome is not None
    twice = apply_operator(InsertVerifier(), once.genome, random.Random(1), MutationContext())
    assert twice.genome is not None
    return twice.genome


def _stricter_threshold(genome: TopologyGenome, verifier_id: str) -> TopologyGenome:
    node = genome.graph.nodes[verifier_id]
    relaxed = node.model_copy(update={"threshold": 0.5})
    graph = genome.graph.model_copy(update={"nodes": {**genome.graph.nodes, verifier_id: relaxed}})
    return genome.model_copy(update={"graph": graph}).with_id()


def test_clusters_expose_one_entry_and_one_exit() -> None:
    found = clusters(_twice_verified().graph)
    assert {cluster.root for cluster in found} == {"check", "extract_check", "extract_check_2"}
    sizes = {cluster.root: cluster.size for cluster in found}
    assert sizes["check"] == 1
    assert sizes["extract_check"] == 2
    assert sizes["extract_check_2"] == 3
    assert all(cluster.exit[0] == "output" for cluster in found)


def test_subtree_swap_replaces_a_cluster_with_a_matching_one() -> None:
    left = _twice_verified()
    right = _stricter_threshold(left, "check")
    attempt = apply_crossover(SubtreeSwap(), left, right, random.Random(2), MutationContext())
    assert attempt.genome is not None, attempt.reason
    child = attempt.genome
    assert validate_graph(child.graph) == []
    assert child.lineage.operators[-1].startswith("C-1.subtree_swap:")
    assert child.lineage.generation == left.lineage.generation + 1
    swapped = [node for node in child.graph.nodes.values() if node.kind == "verifier"]
    assert any(getattr(node, "threshold", 1.0) == 0.5 for node in swapped)


def test_subtree_swap_declines_without_a_matching_signature() -> None:
    attempt = apply_crossover(
        SubtreeSwap(), seed_naive(), seed_parallel(), random.Random(0), MutationContext()
    )
    assert attempt.genome is None
    assert attempt.reason == "not_applicable"


def test_subtree_swap_keeps_every_node_id_unique() -> None:
    left = _twice_verified()
    right = _twice_verified()
    attempt = apply_crossover(SubtreeSwap(), left, right, random.Random(7), MutationContext())
    assert attempt.genome is not None
    ids = list(attempt.genome.graph.nodes)
    assert len(ids) == len(set(ids))
    for node in attempt.genome.graph.nodes.values():
        if isinstance(node, LLMNode):
            assert node.output_schema is not None
