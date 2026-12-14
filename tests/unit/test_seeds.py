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
