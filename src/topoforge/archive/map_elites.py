"""MAP-Elites archive (SPEC §6).

The grid is keyed by integer bin indices — never by float tuples, whose keys collide — and its
bins are logarithmic per track. Replacement is lexicographic: SLA satisfaction, then fitness,
then cost, then p95, then the genome hash, so two runs that see the same metrics keep the same
elite.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ..eval.metrics import FitnessWeights, Metrics, SlaSpec, fitness, percentile, sla_ok
from ..ir import TopologyGenome

# SPEC §6.1: log bin edges per track.
TRACK_BOUNDS: dict[str, dict[str, tuple[float, float]]] = {
    "a": {"cost": (1e-3, 1e-1), "latency": (2_000.0, 30_000.0)},
    "b": {"cost": (2e-4, 2e-2), "latency": (300.0, 6_000.0)},
}


def log_index(value: float, low: float, high: float, bins: int) -> int:
    """Bin an observation on a log scale, clamped to ``[0, bins - 1]``."""
    if bins < 1:
        raise ValueError("bins must be >= 1")
    if value <= 0 or low <= 0 or high <= low:
        return 0
    position = math.log(value / low) / math.log(high / low)
    return min(bins - 1, max(0, math.floor(position * bins)))


@dataclass(frozen=True)
class GridSpec:
    cost_lo: float
    cost_hi: float
    latency_lo: float
    latency_hi: float
    cost_bins: int = 8
    latency_bins: int = 8

    @classmethod
    def for_track(cls, track: str = "a", *, cost_bins: int = 8, latency_bins: int = 8) -> GridSpec:
        if track not in TRACK_BOUNDS:
            raise KeyError(f"no descriptor bounds for track '{track}'")
        bounds = TRACK_BOUNDS[track]
        return cls(
            cost_lo=bounds["cost"][0],
            cost_hi=bounds["cost"][1],
            latency_lo=bounds["latency"][0],
            latency_hi=bounds["latency"][1],
            cost_bins=cost_bins,
            latency_bins=latency_bins,
        )

    @classmethod
    def calibrate(
        cls,
        metrics: Sequence[Metrics],
        *,
        track: str = "a",
        cost_bins: int = 8,
        latency_bins: int = 8,
    ) -> GridSpec:
        """Widen/narrow the base bounds to the observed 5th-95th percentile (SPEC §6.1)."""
        base = cls.for_track(track, cost_bins=cost_bins, latency_bins=latency_bins)
        if not metrics:
            return base
        costs = [value.cost_usd_per_run for value in metrics if value.cost_usd_per_run > 0]
        latencies = [value.p95_latency_ms for value in metrics if value.p95_latency_ms > 0]
        cost_lo, cost_hi = _range(costs, base.cost_lo, base.cost_hi)
        latency_lo, latency_hi = _range(latencies, base.latency_lo, base.latency_hi)
        return cls(
            cost_lo=cost_lo,
            cost_hi=cost_hi,
            latency_lo=latency_lo,
            latency_hi=latency_hi,
            cost_bins=cost_bins,
            latency_bins=latency_bins,
        )

    def cost_index(self, value: float) -> int:
        return log_index(value, self.cost_lo, self.cost_hi, self.cost_bins)

    def latency_index(self, value: float) -> int:
        return log_index(value, self.latency_lo, self.latency_hi, self.latency_bins)

    def cell(self, metrics: Metrics) -> tuple[int, int]:
        return (
            self.cost_index(metrics.cost_usd_per_run),
            self.latency_index(metrics.p95_latency_ms),
        )

    def as_dict(self) -> dict[str, float | int]:
        return {
            "cost_lo": self.cost_lo,
            "cost_hi": self.cost_hi,
            "latency_lo": self.latency_lo,
            "latency_hi": self.latency_hi,
            "cost_bins": self.cost_bins,
            "latency_bins": self.latency_bins,
        }


def _range(values: Sequence[float], default_low: float, default_high: float) -> tuple[float, float]:
    if len(values) < 2:
        return default_low, default_high
    low = percentile(values, 0.05)
    high = percentile(values, 0.95)
    if low <= 0 or high <= low:
        return default_low, default_high
    return low, high


@dataclass(frozen=True)
class Elite:
    genome: TopologyGenome
    metrics: Metrics
    generation: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "genome_id": self.genome.genome_id,
            "generation": self.generation,
            **self.metrics.as_report_row(),
        }


# p95 is a measured number. Two runs of the *same* genome differ by a fraction of a millisecond
# in-process and by a few percent on a provider, with no change in behaviour — so a difference
# below max(1 ms, 1%) is not a difference. Without this floor the wall clock picks which of two
# otherwise identical elites holds a cell, and AC-2.6 (bit-for-bit rerun) cannot hold.
P95_NOISE_FLOOR = 0.01
P95_ABSOLUTE_FLOOR_MS = 1.0


def _same_p95(left: float, right: float) -> bool:
    floor = max(P95_ABSOLUTE_FLOOR_MS, P95_NOISE_FLOOR * max(left, right))
    return abs(left - right) < floor


def rank_key(elite: Elite, sla: SlaSpec, weights: FitnessWeights) -> tuple[int, float, float, str]:
    """Deterministic part of the replacement order (SPEC §6.2): SLA, fitness, cost, hash."""
    return (
        0 if sla_ok(elite.metrics, sla) else 1,
        -fitness(elite.metrics, sla, weights),
        elite.metrics.cost_usd_per_run,
        elite.genome.genome_id,
    )


def better(
    candidate: Elite,
    current: Elite,
    sla: SlaSpec,
    weights: FitnessWeights,
    *,
    spec: GridSpec | None = None,
) -> bool:
    """True when ``candidate`` replaces ``current`` in its cell (SPEC §6.2, p95 within noise).

    ``spec`` is the grid the two are competing in. Inside one cell both elites already share a
    latency *bin*, so a p95 difference between them is smaller than the grid can express — it is
    the wall clock talking, not the candidate. Comparing it anyway let the measurement pick which
    of two otherwise identical elites held a cell, and two runs of the same seed then disagreed
    (AC-2.6); with the grid supplied, sub-bin differences defer to the genome hash.
    """
    left = rank_key(candidate, sla, weights)
    right = rank_key(current, sla, weights)
    if left[:3] != right[:3]:
        return left[:3] < right[:3]
    same_bin = spec is not None and spec.latency_index(
        candidate.metrics.p95_latency_ms
    ) == spec.latency_index(current.metrics.p95_latency_ms)
    if not same_bin and not _same_p95(
        candidate.metrics.p95_latency_ms, current.metrics.p95_latency_ms
    ):
        return candidate.metrics.p95_latency_ms < current.metrics.p95_latency_ms
    return candidate.genome.genome_id < current.genome.genome_id


class Archive:
    """The 8x8 (by default) grid of elites."""

    def __init__(
        self, spec: GridSpec, *, sla: SlaSpec, weights: FitnessWeights, track: str = "a"
    ) -> None:
        self.spec = spec
        self.sla = sla
        self.weights = weights
        self.track = track
        self._cells: dict[tuple[int, int], Elite] = {}

    def insert(self, genome: TopologyGenome, metrics: Metrics, generation: int) -> Elite | None:
        """Store the genome in its cell if it wins; return the elite it replaced, if any."""
        cell = self.spec.cell(metrics)
        candidate = Elite(genome=genome, metrics=metrics, generation=generation)
        current = self._cells.get(cell)
        if current is None or better(candidate, current, self.sla, self.weights, spec=self.spec):
            self._cells[cell] = candidate
            return current
        return None

    def coverage(self) -> int:
        return len(self._cells)

    def capacity(self) -> int:
        return self.spec.cost_bins * self.spec.latency_bins

    def elites(self) -> list[Elite]:
        return [self._cells[cell] for cell in sorted(self._cells)]

    def get(self, cell: tuple[int, int]) -> Elite | None:
        return self._cells.get(cell)

    def to_json(self, *, generated_at: str) -> dict[str, Any]:
        return {
            "track": self.track,
            "generated_at": generated_at,
            "grid": self.spec.as_dict(),
            "coverage": self.coverage(),
            "capacity": self.capacity(),
            "cells": [
                {"cost_bin": cell[0], "latency_bin": cell[1], **elite.as_dict()}
                for cell, elite in sorted(self._cells.items())
            ],
        }


__all__ = [
    "TRACK_BOUNDS",
    "Archive",
    "Elite",
    "GridSpec",
    "better",
    "log_index",
    "rank_key",
]
