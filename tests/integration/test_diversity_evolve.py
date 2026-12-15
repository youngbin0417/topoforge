"""The probe inside the loop: every generation is narrowed, and the manifest says so (SPEC §5.6).

The unit tests pin the probe's own rules. These check the wiring: that the loop probes generation 0
and every offspring batch, that the dropped candidates are recorded with a reason, that turning the
probe off restores the old behaviour, and that the narrowing is deterministic under one seed
(AC-2.6).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.scripted import ScriptedProvider
from tests.support import tiny_config
from topoforge.benchmarks.common.protocol import Item
from topoforge.config import DiversitySection
from topoforge.evolution import evolve


def _config(small_dataset: Path, **overrides: object):
    config = tiny_config(**overrides)
    return config.model_copy(
        update={"dataset": config.dataset.model_copy(update={"path": str(small_dataset)})}
    )


async def test_every_generation_is_probed_and_recorded(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    config = _config(small_dataset, generations=2)
    result = await evolve(
        config,
        out_root=tmp_path / "runs",
        run_id="probe-on",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    log = result.manifest["diversity"]
    assert len(log) == len(result.generations), "one probe per generation that ran"
    first = log[0]
    assert set(first) == {"probed", "behaviours", "kept", "dropped", "item_evals", "narrowed"}
    assert first["narrowed"] is True, "a fixture batch of distinct structures has duplicates"
    assert first["probed"] >= config.diversity.width_min
    assert first["behaviours"] <= first["probed"]
    assert first["kept"] <= config.run.population
    assert first["kept"] + first["dropped"] == first["probed"]
    assert sum(entry["dropped"] for entry in log) > 0, "a fixture batch has duplicates"

    rejected = [
        json.loads(line)
        for line in (result.run_dir / "mutations_rejected.jsonl").read_text().splitlines()
    ]
    duplicates = [row for row in rejected if row["reason"] == "duplicate_behaviour"]
    assert duplicates, "dropped candidates are recorded with a reason"
    assert all(row["operator"] == "-" for row in duplicates)


async def test_the_generation_asha_sees_is_the_kept_pool(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    """``evaluated`` counts the candidates ASHA ran, so it tracks what the probe kept."""
    result = await evolve(
        _config(small_dataset, generations=1),
        out_root=tmp_path / "runs",
        run_id="probe-narrow",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    kept = result.manifest["diversity"][0]["kept"]
    assert result.generations[0].evaluated <= kept


async def test_turning_the_probe_off_evaluates_the_whole_generation(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    config = _config(small_dataset, generations=1).model_copy(
        update={"diversity": DiversitySection(probe_items=0)}
    )
    result = await evolve(
        config,
        out_root=tmp_path / "runs",
        run_id="probe-off",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    assert result.manifest["diversity"] == []
    assert result.generations[0].evaluated == config.run.population
    rejected = (result.run_dir / "mutations_rejected.jsonl").read_text()
    assert "duplicate_behaviour" not in rejected


@pytest.mark.parametrize("probe_items", [0, 8])
async def test_the_same_seed_probes_the_same_way_twice(
    tmp_path: Path, small_dataset: Path, small_items: list[Item], probe_items: int
) -> None:
    """AC-2.6 with the probe on: the narrowing itself has to be reproducible."""
    config = _config(small_dataset, generations=2).model_copy(
        update={"diversity": DiversitySection(probe_items=probe_items)}
    )

    async def run(run_id: str):
        return await evolve(
            config,
            out_root=tmp_path / "runs",
            run_id=run_id,
            provider_factory=lambda: ScriptedProvider(small_items),
            generated_at="2026-12-15T09:00:00+09:00",
        )

    first = await run("repro-probe-a")
    second = await run("repro-probe-b")
    assert first.manifest["diversity"] == second.manifest["diversity"]
    assert [(record.best_genome_id, record.evaluated) for record in first.generations] == [
        (record.best_genome_id, record.evaluated) for record in second.generations
    ]
    assert first.best.genome_id == second.best.genome_id
    assert first.archive.coverage() == second.archive.coverage()
