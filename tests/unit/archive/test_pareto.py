"""Pareto extraction: three objectives, SLA filter, deterministic rank (SPEC §6.3)."""

from __future__ import annotations

from topoforge.archive import (
    Archive,
    Elite,
    GridSpec,
    dominates,
    front_members,
    pareto_document,
    select,
)
from topoforge.eval.metrics import FitnessWeights, Metrics, SlaSpec
from topoforge.ir import TopologyGenome, validate_graph
from topoforge.seeds import seed_naive, seed_verified


def _metrics(**overrides: object) -> Metrics:
    payload: dict[str, object] = {
        "provider_mode": "fixture",
        "n_items": 20,
        "pass_rate": 0.9,
        "p95_latency_ms": 2_000.0,
        "cost_usd_per_run": 0.001,
        "schema_violation_rate": 0.0,
    }
    payload.update(overrides)
    return Metrics.model_validate(payload)


def _genome(name: str) -> TopologyGenome:
    """A distinct genome per name, so elites do not collide on genome_id."""
    base = seed_naive()
    node = base.graph.nodes["extract"]
    graph = base.graph.model_copy(
        update={
            "nodes": {
                "extract": node.model_copy(update={"label": name}),
            }
        }
    )
    genome = base.model_copy(update={"graph": graph}).with_id()
    assert [d for d in validate_graph(genome.graph) if d.severity == "error"] == []
    return genome


def _elite(name: str, **metrics: object) -> Elite:
    return Elite(_genome(name), _metrics(**metrics), generation=1)


def test_dominance_needs_a_strict_improvement() -> None:
    assert dominates(_metrics(pass_rate=0.95), _metrics(pass_rate=0.90)) is True
    assert dominates(_metrics(pass_rate=0.90), _metrics(pass_rate=0.90)) is False
    assert (
        dominates(_metrics(pass_rate=0.95, cost_usd_per_run=0.002), _metrics(pass_rate=0.95))
        is False
    )
    assert (
        dominates(_metrics(pass_rate=0.95, cost_usd_per_run=0.0005), _metrics(pass_rate=0.95))
        is True
    )


def test_front_keeps_the_non_dominated_members_only() -> None:
    elites = [
        _elite("cheap", pass_rate=0.80, cost_usd_per_run=0.0005, p95_latency_ms=1_500.0),
        _elite("balanced", pass_rate=0.95, cost_usd_per_run=0.0020, p95_latency_ms=2_000.0),
        _elite("accurate", pass_rate=0.99, cost_usd_per_run=0.0100, p95_latency_ms=3_000.0),
        _elite("dominated", pass_rate=0.50, cost_usd_per_run=0.0500, p95_latency_ms=9_000.0),
    ]
    permissive = SlaSpec(min_pass_rate=0.0, max_p95_latency_ms=100_000, max_cost_usd_per_run=1.0)
    members, satisfied = front_members(elites, permissive)
    names = {elite.genome.graph.nodes["extract"].label for elite in members}  # type: ignore[union-attr]
    assert names == {"cheap", "balanced", "accurate"}
    assert satisfied is True  # 'balanced' and 'accurate' do meet this permissive SLA
    ranked = [elite.metrics.pass_rate for elite in members]
    assert ranked == sorted(ranked, reverse=True)


def test_front_is_reported_unsatisfied_when_the_sla_is_out_of_reach() -> None:
    elites = [_elite("only", pass_rate=0.42)]
    document = pareto_document(
        elites,
        sla=SlaSpec(min_pass_rate=0.95),
        weights=FitnessWeights(),
        track="a",
        generated_at="2026-12-14T21:00:00+09:00",
    )
    assert document["sla_satisfied"] is False
    assert len(document["front"]) == 1
    entry = document["front"][0]
    assert entry["rank"] == 1
    assert entry["provider_mode"] == "fixture"
    assert entry["n_items"] == 20


def test_front_filters_to_sla_satisfying_elites_when_any_exist() -> None:
    sla = SlaSpec(min_pass_rate=0.95, max_cost_usd_per_run=0.03)
    elites = [
        _elite("passing", pass_rate=0.96, cost_usd_per_run=0.004),
        _elite("cheap-but-weak", pass_rate=0.50, cost_usd_per_run=0.0001),
    ]
    members, satisfied = front_members(elites, sla)
    assert satisfied is True
    assert [elite.genome.graph.nodes["extract"].label for elite in members] == ["passing"]


def test_an_archive_of_eight_cells_produces_a_usable_front() -> None:
    """AC-2.5's shape: the grid fills, and the front is a real non-dominated set."""
    archive = Archive(GridSpec.for_track("a"), sla=SlaSpec(), weights=FitnessWeights())
    for index in range(16):
        # 8 cost bins x 2 latency bands, so every cell is genuinely occupied.
        metrics = _metrics(
            pass_rate=0.60 + 0.02 * index,
            cost_usd_per_run=10 ** (-3 + 2 * ((index % 8) / 7)),
            p95_latency_ms=2_000.0 * (2.0 ** (index // 8)),
        )
        archive.insert(_genome(f"g{index}"), metrics, generation=index)
    assert archive.coverage() >= 8
    document = pareto_document(
        archive.elites(),
        sla=SlaSpec(),
        weights=FitnessWeights(),
        track="a",
        generated_at="2026-12-14T21:00:00+09:00",
    )
    assert len(document["front"]) >= 3
    assert [entry["rank"] for entry in document["front"]] == list(
        range(1, len(document["front"]) + 1)
    )


def test_select_honours_the_objective() -> None:
    sla = SlaSpec(min_pass_rate=0.0, max_p95_latency_ms=100_000, max_cost_usd_per_run=1.0)
    weights = FitnessWeights()
    elites = [
        _elite("cheap", pass_rate=0.80, cost_usd_per_run=0.0005, p95_latency_ms=1_500.0),
        _elite("fast", pass_rate=0.85, cost_usd_per_run=0.0040, p95_latency_ms=1_100.0),
        _elite("accurate", pass_rate=0.99, cost_usd_per_run=0.0200, p95_latency_ms=4_000.0),
    ]
    assert (
        select(elites, "cost", sla=sla, weights=weights).genome.graph.nodes["extract"].label
        == "cheap"
    )  # type: ignore[union-attr]
    assert (
        select(elites, "latency", sla=sla, weights=weights).genome.graph.nodes["extract"].label
        == "fast"
    )  # type: ignore[union-attr]
    assert (
        select(elites, "balanced", sla=sla, weights=weights).genome.graph.nodes["extract"].label
        == "accurate"
    )  # type: ignore[union-attr]
    assert select([], "balanced", sla=sla, weights=weights) is None


def test_select_prefers_an_sla_satisfying_genome() -> None:
    sla = SlaSpec(min_pass_rate=0.95)
    weights = FitnessWeights()
    elites = [
        _elite("weak", pass_rate=0.30, cost_usd_per_run=0.0001),
        _elite("ok", pass_rate=0.96, cost_usd_per_run=0.0100),
    ]
    chosen = select(elites, "cost", sla=sla, weights=weights)
    assert chosen is not None
    assert chosen.genome.graph.nodes["extract"].label == "ok"  # type: ignore[union-attr]
    assert seed_verified().genome_id != chosen.genome.genome_id
