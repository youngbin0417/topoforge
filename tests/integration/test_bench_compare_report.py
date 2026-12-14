"""bench-compare end to end: the command writes both files and a run keeps its baseline."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from typer.testing import CliRunner

from tests.scripted import ScriptedProvider
from tests.support import tiny_config, write_compare_run
from topoforge.benchmarks.common.protocol import Item
from topoforge.cli import app
from topoforge.evolution import evolve
from topoforge.evolution.compare_report import compare_runs

runner = CliRunner()

FRONT = [("g_front0000000001", 0.63, 260.0, 0.001), ("g_front0000000002", 0.62, 2.0, 0.0004)]
DOMINATED = [("g_dominated000001", 0.50, 300.0, 0.002)]
BEST = ("g_front0000000001", 0.63, 260.0, 0.001)
BASELINE = ("seed:naive", 0.01, 2.0, 0.00038)


def _runs(tmp_path: Path, **overrides: object) -> tuple[Path, Path]:
    options: dict[str, object] = {
        "best": BEST,
        "front": FRONT,
        "dominated": DOMINATED,
        "baseline": BASELINE,
    }
    options.update(overrides)
    a = write_compare_run(tmp_path / "runs" / "a", track="a", run_id="run-a", **options)
    b = write_compare_run(tmp_path / "runs" / "b", track="b", run_id="run-b", **options)
    return a, b


def test_cli_bench_compare_writes_a_report_and_a_chart(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    target = tmp_path / "out"
    result = runner.invoke(app, ["bench-compare", str(a), str(b), "--report-dir", str(target)])
    assert result.exit_code == 0, result.output
    assert "report ->" in result.output
    assert "chart  ->" in result.output
    assert (target / "report.md").is_file()
    assert ElementTree.parse(target / "pareto.svg").getroot().tag.endswith("svg")


def test_cli_bench_compare_defaults_to_the_out_root(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    root = tmp_path / "bench"
    result = runner.invoke(app, ["bench-compare", str(a), str(b), "--out", str(root)])
    assert result.exit_code == 0, result.output
    assert (root / "compare" / "report.md").is_file()
    assert (root / "compare" / "pareto.svg").is_file()


def test_cli_bench_compare_json_names_both_files(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    result = runner.invoke(
        app,
        ["bench-compare", str(a), str(b), "--report-dir", str(tmp_path / "o"), "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert Path(payload["report"]).is_file()
    assert Path(payload["chart"]).is_file()
    assert Path(payload["json"]).is_file()


def test_cli_bench_compare_rejects_an_unknown_axis(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    result = runner.invoke(app, ["bench-compare", str(a), str(b), "--x-axis", "macro_f1"])
    assert result.exit_code == 2
    assert "--x-axis" in result.output


def test_cli_bench_compare_needs_two_real_runs(tmp_path: Path) -> None:
    result = runner.invoke(app, ["bench-compare", str(tmp_path / "nope"), str(tmp_path / "nope2")])
    assert result.exit_code == 1
    assert "no run artifacts" in result.output


async def test_evolve_records_the_single_prompt_baseline(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    config = tiny_config(generations=0).model_copy(
        update={"dataset": tiny_config().dataset.model_copy(update={"path": str(small_dataset)})}
    )
    result = await evolve(
        config,
        out_root=tmp_path / "runs",
        run_id="baseline",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    payload = json.loads((result.run_dir / "artifacts" / "baselines.json").read_text("utf-8"))
    assert payload["baseline_label"] == "seed:naive"
    naive = next(row for row in payload["rows"] if row["label"] == "seed:naive")
    assert naive["metrics"]["provider_mode"] == "fixture"
    assert naive["metrics"]["n_items"] > 0

    other = write_compare_run(
        tmp_path / "runs" / "b", track="b", run_id="b", best=BEST, front=FRONT, dominated=DOMINATED
    )
    comparison = compare_runs(result.run_dir, other, out_root=tmp_path / "bench")
    text = comparison.report_path.read_text(encoding="utf-8")
    assert "베이스라인 `seed:naive`" in text
    assert "pt pt-baseline" in comparison.chart_path.read_text(encoding="utf-8")
