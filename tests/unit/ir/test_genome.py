"""Graph immutability and genome identity (SPEC §4.4, §4.5, cases 12 and 22)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.unit.ir.helpers import LOAN_OBJECT, verified_graph
from topoforge.ir import Graph, Lineage, TopologyGenome


def test_genome_content_hash_is_stable_for_same_structure() -> None:
    first = TopologyGenome(graph=verified_graph())
    second = TopologyGenome(graph=verified_graph())
    assert first.content_hash() == second.content_hash()
    assert first.with_id().genome_id == second.with_id().genome_id
    assert first.with_id().genome_id.startswith("g_")
    assert len(first.with_id().genome_id) == len("g_") + 16


def test_genome_hash_ignores_genome_id_and_lineage() -> None:
    base = TopologyGenome(graph=verified_graph())
    other = base.model_copy(
        update={
            "genome_id": "g_deadbeefdeadbeef",
            "lineage": Lineage(generation=7, parents=("g_1",), operators=("S-1.insert_verifier",)),
        }
    )
    assert other.content_hash() == base.content_hash()


def test_genome_hash_changes_when_model_policy_changes() -> None:
    base = TopologyGenome(graph=verified_graph())
    policy = base.model_policy.model_copy(
        update={"tiers": {**base.model_policy.tiers, "small": "gpt-4.1-nano"}}
    )
    assert base.model_copy(update={"model_policy": policy}).content_hash() != base.content_hash()


def test_genome_hash_changes_when_graph_changes() -> None:
    base = TopologyGenome(graph=verified_graph())
    changed_graph = base.graph.model_copy(update={"max_loop_iterations": 1})
    assert base.model_copy(update={"graph": changed_graph}).content_hash() != base.content_hash()


def test_genome_survives_json_round_trip() -> None:
    genome = TopologyGenome(graph=verified_graph()).with_id()
    restored = TopologyGenome.model_validate_json(genome.model_dump_json())
    assert restored == genome
    assert restored.content_hash() == genome.content_hash()


def test_genome_round_trip_preserves_node_kinds() -> None:
    genome = TopologyGenome(graph=verified_graph()).with_id()
    restored = TopologyGenome.model_validate_json(genome.model_dump_json())
    assert restored.graph.nodes["check"].kind == "verifier"
    assert restored.graph.nodes["extract"].output_schema == LOAN_OBJECT


def test_graph_is_frozen() -> None:
    graph = verified_graph()
    with pytest.raises(ValidationError):
        graph.entry = "check"
    with pytest.raises(ValidationError):
        Graph.model_validate({**graph.model_dump(), "unknown_field": 1})


def test_graph_rejects_unknown_node_kind() -> None:
    payload = {
        "nodes": {"a": {"kind": "teleporter", "id": "a"}},
        "edges": [],
        "entry": "a",
        "outputs": {"final": {"node": "a", "port": "text"}},
    }
    with pytest.raises(ValidationError):
        TopologyGenome.model_validate({"graph": payload})


def test_graph_max_loop_iterations_is_bounded() -> None:
    with pytest.raises(ValidationError):
        Graph.model_validate({**verified_graph().model_dump(), "max_loop_iterations": 99})


def test_graph_nested_dicts_are_shallow_frozen() -> None:
    """Frozen blocks attribute assignment, not in-place dict edits (SPEC §4.1 caveat).

    Mutators must build new graphs via `model_copy`; this test pins current behaviour so a
    future deep-freeze change is a deliberate decision, not an accident.
    """
    graph = verified_graph()
    graph.outputs["extra"] = graph.outputs["final"]
    assert "extra" in graph.outputs


def test_model_policy_defaults_cover_all_tiers() -> None:
    genome = TopologyGenome(graph=verified_graph())
    assert set(genome.model_policy.tiers) == {"nano", "small", "medium", "large"}
    assert genome.model_policy.tiers["medium"] == "gpt-4.1"


def test_genome_schema_version_is_fixed_to_one() -> None:
    with pytest.raises(ValidationError):
        TopologyGenome.model_validate(
            {
                "schema_version": 2,
                "graph": verified_graph().model_dump(),
            }
        )


def test_budget_spec_defaults() -> None:
    genome = TopologyGenome(graph=verified_graph())
    assert genome.budget.max_p95_latency_ms == 20_000
    assert genome.budget.max_cost_usd_per_run == 0.05
