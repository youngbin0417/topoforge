"""Metrics: nearest-rank percentiles, fitness penalties, SLA and repeats (SPEC §5.1, §5.9)."""

from __future__ import annotations

import pytest

from topoforge.eval.metrics import (
    FitnessWeights,
    Metrics,
    SlaSpec,
    ci95,
    fitness,
    mean_metrics,
    percentile,
    sla_ok,
)


def _metrics(**overrides: object) -> Metrics:
    payload: dict[str, object] = {
        "provider_mode": "fixture",
        "n_items": 20,
        "pass_rate": 1.0,
        "p95_latency_ms": 1_000.0,
        "cost_usd_per_run": 0.001,
        "schema_violation_rate": 0.0,
    }
    payload.update(overrides)
    return Metrics.model_validate(payload)


def test_percentile_is_nearest_rank_without_interpolation() -> None:
    values = [float(value) for value in range(1, 11)]
    assert percentile(values, 0.95) == 10.0
    assert percentile(values, 0.5) == 5.0
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.0
    assert percentile([7.0], 0.95) == 7.0
    assert percentile([], 0.95) == 0.0


def test_percentile_rejects_an_out_of_range_quantile() -> None:
    with pytest.raises(ValueError):
        percentile([1.0], 0.0)


def test_fitness_is_pass_rate_when_nothing_breaches_the_sla() -> None:
    sla = SlaSpec()
    assert fitness(_metrics(pass_rate=0.8), sla, FitnessWeights()) == pytest.approx(0.8)


def test_fitness_penalises_latency_and_cost_overage() -> None:
    sla = SlaSpec(max_p95_latency_ms=1_000, max_cost_usd_per_run=0.01)
    metrics = _metrics(pass_rate=0.5, p95_latency_ms=2_000.0, cost_usd_per_run=0.02)
    # 0.5 - 0.5*(2-1) - 0.5*(2-1) - 1.0*0.0
    assert fitness(metrics, sla, FitnessWeights()) == pytest.approx(0.5 - 0.5 - 0.5)


def test_fitness_subtracts_schema_violations_weighted() -> None:
    sla = SlaSpec()
    metrics = _metrics(pass_rate=0.9, schema_violation_rate=0.1)
    assert fitness(metrics, sla, FitnessWeights(schema_violation=2.0)) == pytest.approx(0.7)


def test_sla_ok_requires_every_threshold() -> None:
    sla = SlaSpec(
        min_pass_rate=0.9,
        max_p95_latency_ms=5_000,
        max_cost_usd_per_run=0.02,
        max_schema_violation_rate=0.01,
    )
    assert sla_ok(_metrics(pass_rate=0.9), sla) is True
    assert sla_ok(_metrics(pass_rate=0.89), sla) is False
    assert sla_ok(_metrics(p95_latency_ms=5_001.0), sla) is False
    assert sla_ok(_metrics(cost_usd_per_run=0.021), sla) is False
    assert sla_ok(_metrics(schema_violation_rate=0.02), sla) is False


def test_mean_metrics_averages_repeats_and_keeps_the_condition() -> None:
    averaged = mean_metrics(
        [
            _metrics(pass_rate=0.6, cost_usd_per_run=0.002),
            _metrics(pass_rate=0.8, cost_usd_per_run=0.004),
        ]
    )
    assert averaged.pass_rate == pytest.approx(0.7)
    assert averaged.cost_usd_per_run == pytest.approx(0.003)
    assert averaged.provider_mode == "fixture"
    assert averaged.n_items == 20


def test_ci95_of_one_sample_has_zero_width() -> None:
    assert ci95([0.9]) == (0.9, 0.0)


def test_ci95_widens_with_spread() -> None:
    tight = ci95([0.80, 0.81, 0.79])
    wide = ci95([0.40, 0.80, 1.20])
    assert wide[1] > tight[1] > 0.0
