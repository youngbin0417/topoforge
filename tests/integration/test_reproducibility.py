"""AC-2.6: the same seed produces the same genome ids and the same pass rates (SPEC §5.10).

Fixture mode is deterministic by construction, so a difference here is a bug, not noise.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.scripted import ScriptedProvider
from tests.support import tiny_config
from topoforge.benchmarks.common.protocol import Item
from topoforge.evolution import evolve


def _config(small_dataset: Path, **overrides: object):
    config = tiny_config(**overrides)
    return config.model_copy(
        update={"dataset": config.dataset.model_copy(update={"path": str(small_dataset)})}
    )


async def _run(small_dataset: Path, items: list[Item], tmp_path: Path, run_id: str):
    return await evolve(
        _config(small_dataset),
        out_root=tmp_path / "runs",
        run_id=run_id,
        provider_factory=lambda: ScriptedProvider(items),
        generated_at="2026-12-14T21:00:00+09:00",
    )


async def test_two_runs_of_the_same_seed_agree_bit_for_bit(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    first = await _run(small_dataset, small_items, tmp_path, "repro-a")
    second = await _run(small_dataset, small_items, tmp_path, "repro-b")

    # Latency is measured with a monotonic clock, so only the discrete outcomes are compared.
    left = [(record.best_genome_id, record.best_metrics.pass_rate) for record in first.generations]
    right = [
        (record.best_genome_id, record.best_metrics.pass_rate) for record in second.generations
    ]
    assert left == right
    assert first.best.genome_id == second.best.genome_id
    assert first.best.graph == second.best.graph
    assert first.best_metrics.pass_rate == second.best_metrics.pass_rate
    assert first.item_evals == second.item_evals
    assert [elite.genome.genome_id for elite in first.archive.elites()] == [
        elite.genome.genome_id for elite in second.archive.elites()
    ]
    assert [entry["genome_id"] for entry in first.pareto["front"]] == [
        entry["genome_id"] for entry in second.pareto["front"]
    ]
    assert [entry["pass_rate"] for entry in first.pareto["front"]] == [
        entry["pass_rate"] for entry in second.pareto["front"]
    ]


async def test_a_different_seed_explores_something_else(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    first = await _run(small_dataset, small_items, tmp_path, "seed7")
    other_config = _config(small_dataset, seed=99)
    second = await evolve(
        other_config,
        out_root=tmp_path / "runs",
        run_id="seed99",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    assert first.best.genome_id != second.best.genome_id or first.item_evals != second.item_evals


@pytest.mark.slow
async def test_manifest_records_every_reproduction_condition(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    result = await _run(small_dataset, small_items, tmp_path, "manifest-run")
    manifest = result.manifest
    for key in (
        "run_seed",
        "topoforge_version",
        "git_commit",
        "python_version",
        "pydantic_version",
        "provider_mode",
        "dataset",
    ):
        assert key in manifest
    assert manifest["dataset"]["dataset_sha256"]
    assert manifest["dataset"]["n_items"] == len(small_items)
    assert manifest["provider_mode"] == "fixture"
    assert manifest["run_seed"] == 7
    assert manifest["budget_truncated"] is False
    assert asyncio.iscoroutinefunction(evolve)
