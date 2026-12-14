"""Shared helpers for the Phase 2 tests: a tiny run config and a small on-disk dataset."""

from __future__ import annotations

import json
from pathlib import Path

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


__all__ = ["tiny_config", "write_items"]
