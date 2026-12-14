"""End-to-end evolution: artifacts, the archive, the Pareto front and the CLI (AC-2.5 shape)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.scripted import ScriptedProvider
from tests.support import tiny_config
from topoforge.benchmarks.common.protocol import Item
from topoforge.cli import app
from topoforge.evolution import evolve
from topoforge.seeds import build_seeds

runner = CliRunner()


def _config(small_dataset: Path, **overrides: object):
    config = tiny_config(**overrides)
    return config.model_copy(
        update={"dataset": config.dataset.model_copy(update={"path": str(small_dataset)})}
    )


async def test_evolve_writes_a_complete_run_directory(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    result = await evolve(
        _config(small_dataset, generations=3),
        out_root=tmp_path / "runs",
        run_id="e2e",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    run_dir = result.run_dir
    for relative in (
        "manifest.json",
        "pareto.json",
        "best.genome.json",
        "artifacts/metrics.json",
        "archive/archive.json",
        "mutations_rejected.jsonl",
        "report.md",
        "generation_000/population.json",
    ):
        assert (run_dir / relative).is_file(), relative

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_id"] == "e2e"
    assert manifest["track"] == "a"
    assert manifest["provider_mode"] == "fixture"
    assert manifest["archive"]["coverage"] == result.archive.coverage() >= 1

    pareto = json.loads((run_dir / "pareto.json").read_text(encoding="utf-8"))
    assert pareto["track"] == "a"
    assert pareto["front"], "a run must produce at least one Pareto member"
    assert all("provider_mode" in entry and "n_items" in entry for entry in pareto["front"])

    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "provider_mode=fixture" in report
    assert "## 1. 요약" in report
    assert "## 6. 검증하지 못한 것" in report
    assert "AC-2.4" in report and "AC-2.8" in report


async def test_the_best_genome_is_not_a_seed_and_keeps_a_seed_baseline(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    result = await evolve(
        _config(small_dataset, generations=4, population=8, offspring=10),
        out_root=tmp_path / "runs",
        run_id="climb",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    seed_ids = {genome.genome_id for genome in build_seeds("a")}
    assert result.best.genome_id not in seed_ids
    report = (result.run_dir / "report.md").read_text(encoding="utf-8")
    assert "최고 시드 대비 pass_rate 변화" in report
    assert result.item_evals > 0
    assert result.best.lineage.generation >= 1


def test_cli_evolve_writes_a_run_and_prints_the_summary(
    tmp_path: Path, small_dataset: Path
) -> None:
    config_path = tmp_path / "topoforge.toml"
    config_path.write_text(
        "\n".join(
            [
                "[run]",
                'track = "a"',
                "seed = 7",
                "generations = 0",
                "population = 4",
                "offspring = 4",
                "max_item_evals = 4000",
                "max_usd = 100.0",
                "concurrency = 4",
                'provider_mode = "fixture"',
                "",
                "[asha]",
                "rungs = [0.25, 1.0]",
                "eta = 2",
                "k_min = 4",
                "finalists = 2",
                "",
                "[dataset]",
                f'path = "{small_dataset}"',
                'split = "dev"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "evolve",
            "-c",
            str(config_path),
            "--out",
            str(tmp_path / "runs"),
            "--run-id",
            "cli-run",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["run_id"] == "cli-run"
    assert payload["budget_truncated"] is False
    run_dir = Path(payload["run_dir"])
    assert (run_dir / "report.md").is_file()

    grid = runner.invoke(app, ["archive", "ls", str(run_dir)])
    assert grid.exit_code == 0, grid.output
    assert "cells" in grid.output
    front = runner.invoke(app, ["pareto", str(run_dir)])
    assert front.exit_code == 0, front.output
    assert "pareto" in front.output


def test_cli_rejects_an_unknown_track(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        ["evolve", "--track", "zzz", "--generations", "0", "--out", str(tmp_path / "runs")],
    )
    assert result.exit_code == 1
    assert "evolve failed" in result.output


async def test_report_never_claims_a_fixture_number_as_accuracy(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    result = await evolve(
        _config(small_dataset, generations=1),
        out_root=tmp_path / "runs",
        run_id="claims",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    report = (result.run_dir / "report.md").read_text(encoding="utf-8")
    summary = report.split("## 2.", maxsplit=1)[0]
    assert summary.count("[fixture, n_items=") >= 3
    assert "성능 주장이 아니다" in report


@pytest.mark.slow
def test_a_longer_run_does_not_shrink_the_archive(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    """AC-2.5's shape: more generations keep adding cells (and never remove a front member)."""
    short = asyncio.run(
        evolve(
            _config(small_dataset, generations=1, population=8, offspring=10),
            out_root=tmp_path / "runs",
            run_id="short",
            provider_factory=lambda: ScriptedProvider(small_items),
            write=False,
        )
    )
    long = asyncio.run(
        evolve(
            _config(small_dataset, generations=8, population=8, offspring=10),
            out_root=tmp_path / "runs",
            run_id="long",
            provider_factory=lambda: ScriptedProvider(small_items),
            write=False,
        )
    )
    assert long.archive.coverage() >= short.archive.coverage()
    assert len(long.pareto["front"]) >= 1
