"""The hand-written Phase 1 seeds are valid, stable, and match the committed JSON."""

from __future__ import annotations

from pathlib import Path

from topoforge.ir import LLMNode, TopologyGenome, validate_graph
from topoforge.seeds import TRACK_A_LOAN, build_seed, seed_verified

SEED_FILE = Path(__file__).resolve().parents[2] / "seeds" / "track_a" / "seed_verified.json"


def test_seed_verified_has_no_diagnostics() -> None:
    assert validate_graph(seed_verified().graph) == []


def test_seed_verified_is_deterministic() -> None:
    assert seed_verified().genome_id == seed_verified().genome_id
    assert seed_verified().content_hash() == seed_verified().content_hash()


def test_seed_verified_checks_schema_before_output() -> None:
    graph = seed_verified().graph
    assert graph.entry == "extract"
    node = graph.nodes["extract"]
    assert isinstance(node, LLMNode)
    assert node.output_schema == TRACK_A_LOAN
    assert graph.outputs["final"].node == "check"


def test_seed_verified_json_matches_the_builder() -> None:
    payload = SEED_FILE.read_text(encoding="utf-8")
    parsed = TopologyGenome.model_validate_json(payload)
    assert parsed == seed_verified()


def test_build_seed_rejects_unknown_track() -> None:
    import pytest

    with pytest.raises(KeyError):
        build_seed("zzz")


# --- Phase 2 seeds: evolution needs more than one starting point (SPEC §5.2) ------------------


def test_every_phase2_seed_is_valid_and_marked() -> None:
    from topoforge.seeds import build_seeds, seed_naive, seed_parallel

    for genome in (seed_naive(), seed_parallel()):
        assert [item for item in validate_graph(genome.graph) if item.severity == "error"] == []
        assert genome.lineage.generation == 0
        assert genome.lineage.operators[0].startswith("seed:")
        assert genome.genome_id.startswith("g_")
    seeds = build_seeds("a")
    assert [genome.lineage.operators[0] for genome in seeds] == [
        "seed:naive",
        "seed:parallel",
        "seed:router",
        "seed:verified",
    ]
    assert len({genome.genome_id for genome in seeds}) == 4


def test_phase2_seeds_are_deterministic() -> None:
    from topoforge.seeds import build_seeds

    assert [genome.genome_id for genome in build_seeds("a")] == [
        genome.genome_id for genome in build_seeds("a")
    ]


def test_seed_parallel_is_a_three_way_vote_over_verified_output() -> None:
    from topoforge.seeds import seed_parallel

    graph = seed_parallel().graph
    assert graph.entry == "split"
    assert graph.outputs["final"].node == "check"
    fanout = graph.nodes["split"]
    assert fanout.kind == "fanout"
    assert fanout.branches == 3  # type: ignore[union-attr]
    join = graph.nodes["vote"]
    assert join.kind == "join"
    assert join.arity == 3 and join.mode == "vote"  # type: ignore[union-attr]
    llms = [node for node in graph.nodes.values() if node.kind == "llm"]
    assert len(llms) == 3
    assert {node.tier for node in llms} == {"small"}  # type: ignore[union-attr]


def test_build_seed_still_returns_the_emitted_seed() -> None:
    from topoforge.seeds import build_seed

    assert build_seed("a") == seed_verified()
