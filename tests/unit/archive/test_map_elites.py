"""MAP-Elites: log bins, lexicographic replacement, coverage, serialization (SPEC §6.1-6.2)."""

from __future__ import annotations

from topoforge.archive import Archive, Elite, GridSpec, better, log_index
from topoforge.eval.metrics import FitnessWeights, Metrics, SlaSpec, fitness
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


def test_log_bins_clamp_at_both_ends() -> None:
    assert log_index(0.0, 1e-3, 1e-1, 8) == 0
    assert log_index(1e-6, 1e-3, 1e-1, 8) == 0
    assert log_index(1e-1, 1e-3, 1e-1, 8) == 7
    assert log_index(10.0, 1e-3, 1e-1, 8) == 7
    # The geometric middle of the range lands near the middle bin, not in bin 7 or 0.
    assert log_index(1e-2, 1e-3, 1e-1, 8) == 4


def test_track_bounds_follow_the_spec() -> None:
    spec = GridSpec.for_track("a")
    assert (spec.cost_lo, spec.cost_hi) == (1e-3, 1e-1)
    assert (spec.latency_lo, spec.latency_hi) == (2_000.0, 30_000.0)
    grid_b = GridSpec.for_track("b")
    assert (grid_b.cost_lo, grid_b.cost_hi) == (2e-4, 2e-2)


def test_insert_fills_a_cell_then_keeps_the_better_elite() -> None:
    archive = Archive(GridSpec.for_track("a"), sla=SlaSpec(), weights=FitnessWeights())
    weak = archive.insert(seed_naive(), _metrics(pass_rate=0.4), generation=0)
    assert weak is None
    assert archive.coverage() == 1
    cell = archive.spec.cell(_metrics(pass_rate=0.4))
    replaced = archive.insert(seed_verified(), _metrics(pass_rate=0.9), generation=1)
    assert replaced is not None and replaced.metrics.pass_rate == 0.4
    assert archive.get(cell) is not None
    assert archive.get(cell).metrics.pass_rate == 0.9  # type: ignore[union-attr]
    assert archive.coverage() == 1


def test_a_worse_candidate_does_not_displace_an_elite() -> None:
    archive = Archive(GridSpec.for_track("a"), sla=SlaSpec(), weights=FitnessWeights())
    archive.insert(seed_verified(), _metrics(pass_rate=0.9), generation=0)
    assert archive.insert(seed_naive(), _metrics(pass_rate=0.5), generation=1) is None
    assert archive.coverage() == 1


def test_sla_satisfaction_outranks_fitness() -> None:
    """A genome that misses the SLA never displaces one that meets it, even with more accuracy."""
    sla = SlaSpec(min_pass_rate=0.95, max_p95_latency_ms=20_000, max_cost_usd_per_run=0.03)
    weights = FitnessWeights()
    satisfying = Elite(
        seed_verified(), _metrics(pass_rate=0.96, p95_latency_ms=3_000.0), generation=0
    )
    breaching = Elite(seed_naive(), _metrics(pass_rate=0.99, p95_latency_ms=21_000.0), generation=0)
    assert fitness(breaching.metrics, sla, weights) > fitness(satisfying.metrics, sla, weights)
    assert better(breaching, satisfying, sla, weights) is False
    assert better(satisfying, breaching, sla, weights) is True


def test_rank_order_is_deterministic_on_ties() -> None:
    """Identical metrics defer to the genome hash, so two runs keep the same elite (SPEC §6.2)."""
    sla, weights = SlaSpec(), FitnessWeights()
    ids = sorted([seed_verified().genome_id, seed_naive().genome_id])
    by_id = {genome.genome_id: genome for genome in (seed_verified(), seed_naive())}
    lower = Elite(by_id[ids[0]], _metrics(), generation=0)
    higher = Elite(by_id[ids[1]], _metrics(), generation=0)
    assert better(lower, higher, sla, weights) is True
    assert better(higher, lower, sla, weights) is False


def test_serialization_lists_every_filled_cell() -> None:
    archive = Archive(GridSpec.for_track("a"), sla=SlaSpec(), weights=FitnessWeights(), track="a")
    archive.insert(seed_naive(), _metrics(pass_rate=0.4, cost_usd_per_run=0.002), generation=0)
    archive.insert(seed_verified(), _metrics(pass_rate=0.9, cost_usd_per_run=0.02), generation=3)
    document = archive.to_json(generated_at="2026-12-14T21:00:00+09:00")
    assert document["coverage"] == 2
    assert document["capacity"] == 64
    assert len(document["cells"]) == 2
    assert document["generated_at"] == "2026-12-14T21:00:00+09:00"
    for cell in document["cells"]:
        assert 0 <= cell["cost_bin"] < 8
        assert 0 <= cell["latency_bin"] < 8
        assert cell["provider_mode"] == "fixture"
        assert cell["n_items"] == 20


def test_calibration_narrows_the_grid_to_the_observed_spread() -> None:
    observed = [_metrics(cost_usd_per_run=0.001 + 0.0001 * index) for index in range(20)]
    calibrated = GridSpec.calibrate(observed, track="a")
    assert calibrated.cost_lo >= 1e-3
    assert calibrated.cost_hi <= 1e-1
    assert calibrated.cost_lo < calibrated.cost_hi


def test_calibration_falls_back_without_enough_data() -> None:
    assert GridSpec.calibrate([], track="a") == GridSpec.for_track("a")
    assert GridSpec.calibrate([_metrics()], track="a") == GridSpec.for_track("a")
