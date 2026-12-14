"""Shared helpers for the Phase 2 tests: a tiny run config, a small split and run directories."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from topoforge.benchmarks.track_a.dataset import generate
from topoforge.config import (
    ArchiveSection,
    AshaSection,
    DatasetSection,
    EvolutionSection,
    MutationSection,
    RunConfig,
    RunSection,
)
from topoforge.seeds import seed_by_name

GENOME = "g_0000000000000001"


def tiny_config(**run_overrides: object) -> RunConfig:
    run: dict[str, object] = {
        "track": "a",
        "seed": 7,
        "generations": 2,
        "population": 6,
        "offspring": 8,
        "max_item_evals": 20_000,
        "max_usd": 100.0,
        "max_usd_per_generation": 100.0,
        "concurrency": 4,
        "deadline_ms": 10_000,
        "provider_mode": "fixture",
    }
    run.update(run_overrides)
    return RunConfig(
        run=RunSection.model_validate(run),
        asha=AshaSection(rungs=(0.2, 0.5, 1.0), eta=3, k_min=6, finalists=2, repeats=1),
        archive=ArchiveSection(cost_bins=8, latency_bins=8, calibrate=False),
        mutation=MutationSection(structural=6.0, crossover=2.0, max_nodes=12, max_attempts=6),
        evolution=EvolutionSection(elitism=1, tournament_k=3, patience=5, improvement_epsilon=1e-3),
        dataset=DatasetSection(split="dev"),
    )


def write_items(path: Path, *, count: int = 30, seed: int = 4242, prefix: str = "a_test") -> Path:
    """A small synthetic split on disk, so a full rung is cheap in tests."""
    lines = [
        json.dumps(
            {"item_id": item.item_id, "input": item.input, "gold": item.gold, "meta": item.meta},
            ensure_ascii=False,
            sort_keys=True,
        )
        for item in generate(seed=seed, count=count, prefix=prefix)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _metrics(
    row: tuple[str, float, float, float], *, provider_mode: str, n_items: int
) -> dict[str, Any]:
    """``(genome_id, pass_rate, p95_ms, cost)`` as the report-shaped dict a run writes."""
    _, pass_rate, p95, cost = row
    return {
        "provider_mode": provider_mode,
        "n_items": n_items,
        "latency_source": "inproc",
        "pass_rate": pass_rate,
        "p95_latency_ms": p95,
        "p95_planner_overhead_ms": p95,
        "cost_usd_per_run": cost,
        "schema_violation_rate": 0.0,
    }


def write_compare_run(
    path: Path,
    *,
    track: str = "a",
    run_id: str = "run",
    provider_mode: str = "fixture",
    n_items: int = 120,
    best: tuple[str, float, float, float] = ("g_best0000000001", 0.625, 272.0, 0.0016),
    front: Sequence[tuple[str, float, float, float]] = (),
    dominated: Sequence[tuple[str, float, float, float]] = (),
    baseline: tuple[str, float, float, float] | None = ("seed:naive", 0.0, 2.0, 0.0),
    baseline_n_items: int | None = None,
    min_pass_rate: float = 0.8,
    max_p95_latency_ms: int = 3000,
) -> Path:
    """A run directory shaped like ``write_run`` output, small enough to read in a test.

    ``best.genome.json`` is a real seed genome so ``load_track`` parses exactly what a run
    contains; the frontier and dominated ids are fabricated because only their metrics matter.
    """
    genome = seed_by_name(track, "seed:verified")
    path.mkdir(parents=True, exist_ok=True)
    (path / "best.genome.json").write_text(genome.model_dump_json(), encoding="utf-8")
    sla = {
        "min_pass_rate": min_pass_rate,
        "max_p95_latency_ms": max_p95_latency_ms,
        "max_cost_usd_per_run": 0.03,
        "max_schema_violation_rate": 0.005,
    }
    manifest = {
        "run_id": run_id,
        "track": track,
        "provider_mode": provider_mode,
        "dataset": {"split": "dev", "n_items": n_items, "dataset_sha256": "0" * 64},
        "archive": {"coverage": len(front) + len(dominated), "capacity": 64},
        "sla": sla,
        "pareto_front": len(front),
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (path / "artifacts").mkdir(exist_ok=True)
    (path / "artifacts" / "metrics.json").write_text(
        json.dumps(_metrics(best, provider_mode=provider_mode, n_items=n_items)), encoding="utf-8"
    )
    pareto = {
        "track": track,
        "generated_at": "2026-12-15T00:00:00+09:00",
        "sla": sla,
        "sla_satisfied": True,
        "front": [
            {
                "rank": rank,
                "genome_id": row[0],
                "generation": rank,
                "fitness": row[1],
                **_metrics(row, provider_mode=provider_mode, n_items=n_items),
            }
            for rank, row in enumerate(front, start=1)
        ],
    }
    (path / "pareto.json").write_text(json.dumps(pareto), encoding="utf-8")
    (path / "archive").mkdir(exist_ok=True)
    cells = [
        {
            "cost_bin": index % 8,
            "latency_bin": index % 8,
            "generation": index,
            "genome_id": row[0],
            **_metrics(row, provider_mode=provider_mode, n_items=n_items),
        }
        for index, row in enumerate([*front, *dominated])
    ]
    (path / "archive" / "archive.json").write_text(
        json.dumps({"capacity": 64, "coverage": len(cells), "cells": cells}), encoding="utf-8"
    )
    if baseline is not None:
        rows = [
            {
                "label": baseline[0],
                "genome_id": "g_naive0000000001",
                "metrics": _metrics(
                    (GENOME, baseline[1], baseline[2], baseline[3]),
                    provider_mode=provider_mode,
                    n_items=baseline_n_items or n_items,
                ),
            }
        ]
        (path / "artifacts" / "baselines.json").write_text(
            json.dumps({"track": track, "baseline_label": "seed:naive", "rows": rows}),
            encoding="utf-8",
        )
    return path


__all__ = ["GENOME", "tiny_config", "write_compare_run", "write_items"]
