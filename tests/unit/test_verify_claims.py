"""``scripts/verify_claims.py``: the report checker has to reject what it says it rejects."""

from __future__ import annotations

from pathlib import Path

from scripts import verify_claims


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "report.md"
    path.write_text(body, encoding="utf-8")
    return path


def test_a_metric_table_without_provider_mode_fails(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "## 2. 지표\n\n| genome | pass_rate |\n|---|---|\n| g_1 | 0.930 |\n",
    )
    problems = verify_claims.check(path)
    assert problems and "provider_mode" in problems[0]


def test_a_fixture_number_under_the_summary_fails(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "## 1. 요약\n\n| genome | pass_rate | provider_mode | n_items |\n|---|---|---|---|\n"
        "| g_1 | 0.930 | fixture | 120 |\n",
    )
    problems = verify_claims.check(path)
    assert any("요약" in problem for problem in problems)


def test_a_clean_fixture_report_passes(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "## 1. 요약\n\n- 측정하지 않음 (provider_mode=fixture).\n\n"
        "## 2. 지표\n\n| genome | pass_rate | provider_mode | n_items |\n|---|---|---|---|\n"
        "| g_1 | 0.930 | fixture | 120 |\n",
    )
    assert verify_claims.check(path) == []


def test_a_real_summary_passes(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "## 1. 요약\n\n- pass_rate `0.951` [real, n_items=120]\n\n"
        "## 2. 지표\n\n| genome | pass_rate | provider_mode | n_items |\n|---|---|---|---|\n"
        "| g_1 | 0.951 | real | 120 |\n",
    )
    assert verify_claims.check(path) == []


def test_main_exits_non_zero_when_a_report_fails(tmp_path: Path) -> None:
    path = _write(tmp_path, "## 2. 지표\n\n| genome | pass_rate |\n|---|---|\n| g_1 | 0.9 |\n")
    assert verify_claims.main([str(path)]) == 1
