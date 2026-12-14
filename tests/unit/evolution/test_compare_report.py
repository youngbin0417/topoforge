"""bench-report: the comparison says what it measured, and never dresses [T0] up as [T2]."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

from tests.support import write_compare_run
from topoforge.evolution.compare_report import (
    compare_runs,
    evidence_tag,
    is_measurement,
    load_track,
)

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


def _report(tmp_path: Path, **overrides: object) -> tuple[Path, Path, str]:
    a, b = _runs(tmp_path, **overrides)
    result = compare_runs(a, b, out_root=tmp_path / "bench")
    assert result.report_path == tmp_path / "bench" / "compare" / "report.md"
    assert result.report_path.is_file()
    assert result.chart_path.is_file()
    return result.report_path, result.chart_path, result.report_path.read_text(encoding="utf-8")


def test_evidence_tiers_follow_the_provider_mode() -> None:
    assert evidence_tag("fixture") == "[T0]"
    assert evidence_tag("simulated") == "[T0]"
    assert evidence_tag("replay") == "[T1]"
    assert evidence_tag("real") == "[T2]"
    assert is_measurement("real") is True
    assert is_measurement("simulated") is False


def test_compare_writes_markdown_svg_and_json(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    result = compare_runs(a, b, out_root=tmp_path / "bench")
    assert result.chart_path == tmp_path / "bench" / "compare" / "pareto.svg"
    assert result.json_path == tmp_path / "bench" / "compare" / "compare.json"
    assert ElementTree.parse(result.chart_path).getroot().tag.endswith("svg")
    document = json.loads(result.json_path.read_text(encoding="utf-8"))
    assert document["x_axis"] == "cost"
    assert document["tracks"]["a"]["baseline"]["label"] == "seed:naive"
    assert document["tracks"]["b"]["front"][0]["rank"] == 1
    assert document["tracks"]["a"]["evidence"] == "[T0]"


def test_report_dir_option_moves_both_files(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    target = tmp_path / "elsewhere"
    result = compare_runs(a, b, report_dir=target)
    assert result.report_path.parent == target
    assert result.chart_path.parent == target
    assert result.report_path.is_file() and result.chart_path.is_file()


def test_report_puts_the_baseline_next_to_the_evolved_best(tmp_path: Path) -> None:
    _, _, text = _report(tmp_path)
    assert "## 2. 베이스라인 대비" in text
    assert "베이스라인 `seed:naive`" in text
    assert "진화 최선" in text
    assert "`+0.620`" in text
    assert text.count("| a |") >= 2


def test_report_keeps_fixture_numbers_out_of_the_summary(tmp_path: Path) -> None:
    _, _, text = _report(tmp_path)
    summary = text.split("## 1. 요약")[1].split("## 2.")[0]
    assert "측정하지 않음" in summary
    assert "0.63" not in summary

    from scripts import verify_claims

    report_path = tmp_path / "bench" / "compare" / "report.md"
    assert verify_claims.check(report_path) == []


def test_report_promotes_real_numbers_to_the_summary(tmp_path: Path) -> None:
    _, _, text = _report(tmp_path, provider_mode="real")
    summary = text.split("## 1. 요약")[1].split("## 2.")[0]
    assert "pass_rate `0.630`" in summary
    assert "[real, n_items=120]" in summary


def test_report_names_the_front_and_the_dominated_rows(tmp_path: Path) -> None:
    _, _, text = _report(tmp_path)
    assert "## 3. 파레토 프론티어" in text
    assert "## 4. 지배된 후보" in text
    dominated_row = next(line for line in text.splitlines() if "`g_dominated000001`" in line)
    assert "`g_front0000000001`" in dominated_row
    assert "[T0]" in dominated_row


def test_missing_baseline_is_reported_not_invented(tmp_path: Path) -> None:
    _, chart, text = _report(tmp_path, baseline=None)
    assert "baselines.json" in text
    assert "베이스라인 비교를 생략한다" in text
    assert "pt pt-baseline" not in chart.read_text(encoding="utf-8")


def test_a_baseline_measured_on_other_items_is_flagged(tmp_path: Path) -> None:
    _, _, text = _report(tmp_path, baseline_n_items=180)
    assert "측정 항목 수가 달라" in text


def test_x_axis_latency_switches_the_chart_to_p95(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    result = compare_runs(a, b, out_root=tmp_path / "bench", x_axis="latency")
    assert "p95 지연 (ms)" in result.chart_path.read_text(encoding="utf-8")
    assert "`p95_latency_ms`" in result.report_path.read_text(encoding="utf-8")


def test_unknown_x_axis_is_refused(tmp_path: Path) -> None:
    a, b = _runs(tmp_path)
    with pytest.raises(ValueError, match="x_axis"):
        compare_runs(a, b, out_root=tmp_path / "bench", x_axis="macro_f1")  # type: ignore[arg-type]


def test_load_track_rejects_a_directory_that_is_not_a_run(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_track(tmp_path, "a")
