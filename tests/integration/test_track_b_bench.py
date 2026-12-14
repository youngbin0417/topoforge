"""Track B end to end: evolve, bench, compare, and the heldout boundary (SPEC §8.2, AC-3.7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from topoforge.benchmarks.track_b.dataset import generate_dev, write_items
from topoforge.cli import app
from topoforge.config import (
    ArchiveSection,
    AshaSection,
    DatasetSection,
    EvolutionSection,
    MutationSection,
    RunConfig,
    RunSection,
)
from topoforge.eval.dataset import load_dataset
from topoforge.eval.simulated import SimulatedTriageProvider
from topoforge.evolution import evolve
from topoforge.evolution.bench import bench, compare_runs, structure_profile
from topoforge.evolution.tracks import setup_for
from topoforge.ir import validate_graph
from topoforge.seeds import build_seeds, seed_by_name

runner = CliRunner()


def _config(dataset: Path, *, generations: int = 1) -> RunConfig:
    setup = setup_for("b")
    return RunConfig(
        run=RunSection(
            track="b",
            seed=11,
            generations=generations,
            population=6,
            offspring=6,
            max_item_evals=20_000,
            max_usd=50.0,
            max_usd_per_generation=50.0,
            concurrency=4,
            deadline_ms=8_000,
            provider_mode="simulated",
        ),
        sla=setup.sla,
        dataset=DatasetSection(split="dev", path=str(dataset)),
        asha=AshaSection(rungs=(0.5, 1.0), eta=3, k_min=6, finalists=2, repeats=1),
        archive=ArchiveSection(cost_bins=8, latency_bins=8, calibrate=False),
        mutation=MutationSection(structural=6.0, reflective=5.0, crossover=2.0, max_attempts=6),
        evolution=EvolutionSection(elitism=1, tournament_k=3, patience=5, improvement_epsilon=1e-3),
    )


@pytest.fixture()
def track_b_dataset(tmp_path: Path) -> Path:
    return write_items(tmp_path / "b_dev.jsonl", generate_dev(count=24))


def test_heldout_is_refused_outside_the_bench_command() -> None:
    with pytest.raises(PermissionError):
        load_dataset("heldout", track="b")
    assert load_dataset("heldout", track="b", allow_heldout=True)


def test_every_track_b_seed_validates_against_the_track_tools() -> None:
    setup = setup_for("b")
    for genome in build_seeds("b"):
        errors = [
            diagnostic.code
            for diagnostic in validate_graph(genome.graph, tools=dict(setup.tool_types))
            if diagnostic.severity == "error"
        ]
        assert errors == []


async def test_evolve_runs_on_track_b_and_records_its_sla(
    track_b_dataset: Path, tmp_path: Path
) -> None:
    result = await evolve(
        _config(track_b_dataset),
        out_root=tmp_path / "runs",
        run_id="b-e2e",
        provider_factory=lambda: SimulatedTriageProvider(seed=11),
    )
    manifest = json.loads((result.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["track"] == "b"
    assert manifest["provider_mode"] == "simulated"
    assert manifest["sla"]["max_p95_latency_ms"] == 3_000
    assert manifest["sla"]["max_cost_usd_per_run"] == 0.002
    assert result.best.lineage.operators
    assert result.best_metrics.provider_mode == "simulated"
    report = (result.run_dir / "report.md").read_text(encoding="utf-8")
    assert "## 7. 반성 변이 근거" in report


async def test_bench_writes_a_report_whose_claims_verify(
    track_b_dataset: Path, tmp_path: Path
) -> None:
    setup = setup_for("b")
    result = await bench(
        [("seed:search", seed_by_name("b", "seed:search"))],
        track=setup,
        split="golden",
        provider=SimulatedTriageProvider(),
        out_root=tmp_path / "bench",
    )
    text = result.report_path.read_text(encoding="utf-8")
    assert "측정하지 않음" in text  # simulated is not a measurement
    assert "provider_mode" in text and "n_items" in text
    assert "## 4. 구조 대조" in text
    payload = json.loads(result.results_path.read_text(encoding="utf-8"))
    assert payload["track"] == "b"
    assert payload["rows"][0]["metrics"]["provider_mode"] == "simulated"

    from scripts import verify_claims

    assert verify_claims.check(result.report_path) == []


async def test_bench_compare_explains_the_two_tracks(tmp_path: Path) -> None:
    setup_b = setup_for("b")
    bench_result = await bench(
        [("seed:search", seed_by_name("b", "seed:search"))],
        track=setup_b,
        split="golden",
        provider=SimulatedTriageProvider(),
        out_root=tmp_path / "bench",
    )
    run_b = tmp_path / "runs" / "b"
    run_b.mkdir(parents=True)
    (run_b / "manifest.json").write_text(json.dumps({"run_id": "b"}), encoding="utf-8")
    (run_b / "best.genome.json").write_text(
        json.dumps(bench_result.rows[0].genome.model_dump(mode="json")), encoding="utf-8"
    )
    (run_b / "artifacts").mkdir()
    (run_b / "artifacts" / "metrics.json").write_text(
        json.dumps(bench_result.rows[0].metrics.model_dump(mode="json")), encoding="utf-8"
    )
    run_a = tmp_path / "runs" / "a"
    run_a.mkdir(parents=True)
    (run_a / "manifest.json").write_text(json.dumps({"run_id": "a"}), encoding="utf-8")
    (run_a / "best.genome.json").write_text(
        json.dumps(seed_by_name("a", "seed:verified").model_dump(mode="json")), encoding="utf-8"
    )
    result = compare_runs(run_a, run_b, out_root=tmp_path / "bench")
    text = result.report_path.read_text(encoding="utf-8")
    assert "Track A vs Track B" in text
    assert "## 6. 불일치 설명" in text
    assert "검색 툴" in text
    assert result.chart_path.is_file()


def test_structure_profile_reports_the_axes_the_spec_compares() -> None:
    profile = structure_profile(seed_by_name("b", "seed:search").graph)
    assert profile["has_tool"] is True
    assert profile["fanout_width"] == 2
    assert profile["llm_tiers"] == ["small"]


def test_cli_bench_runs_on_a_split(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "bench",
            "--track",
            "b",
            "--split",
            "golden",
            "--seed",
            "seed:search",
            "--provider-mode",
            "simulated",
            "--out",
            str(tmp_path / "bench"),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["track"] == "b"
    assert Path(payload["report"]).is_file()


def test_cli_bench_compare_requires_real_runs(tmp_path: Path) -> None:
    result = runner.invoke(app, ["bench-compare", str(tmp_path / "nope"), str(tmp_path / "nope2")])
    assert result.exit_code == 1
    assert "no run artifacts" in result.output
