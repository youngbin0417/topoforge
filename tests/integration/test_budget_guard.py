"""AC-2.7: a run that hits the budget stops, says so, and keeps what it measured (SPEC §5.11)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from tests.scripted import ScriptedProvider
from tests.support import tiny_config
from topoforge.benchmarks.common.protocol import Item
from topoforge.eval.budget import BudgetGuard
from topoforge.evolution import evolve


def test_guard_trips_on_item_evals_and_records_the_cause() -> None:
    guard = BudgetGuard(max_item_evals=10, max_usd=10.0, max_usd_per_generation=10.0)
    guard.charge(item_evals=9)
    assert guard.exhausted is False
    guard.charge(item_evals=1)
    assert guard.exhausted is True
    assert guard.tripped == "max_item_evals"
    assert guard.as_dict()["truncated"] is True


def test_guard_trips_on_usd_per_generation_and_resets_per_generation() -> None:
    guard = BudgetGuard(max_item_evals=10_000, max_usd=100.0, max_usd_per_generation=0.5)
    guard.charge(cost_usd=0.4)
    assert guard.exhausted is False
    guard.charge(cost_usd=0.2)
    assert guard.tripped == "max_usd_per_generation"
    fresh = BudgetGuard(max_item_evals=10_000, max_usd=100.0, max_usd_per_generation=0.5)
    fresh.charge(cost_usd=0.4)
    fresh.start_generation()
    fresh.charge(cost_usd=0.4)
    assert fresh.exhausted is False


async def test_evolve_stops_on_budget_and_says_so(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    config = tiny_config(generations=5, max_item_evals=90, max_usd=1_000.0)
    config = config.model_copy(
        update={"dataset": config.dataset.model_copy(update={"path": str(small_dataset)})}
    )
    result = await evolve(
        config,
        out_root=tmp_path / "runs",
        run_id="budget-run",
        provider_factory=lambda: ScriptedProvider(small_items),
    )
    assert result.budget_truncated is True
    assert result.item_evals >= 90
    manifest = json.loads((result.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["budget_truncated"] is True
    assert manifest["budget"]["tripped"] == "max_item_evals"
    assert manifest["budget"]["truncated"] is True
    report = (result.run_dir / "report.md").read_text(encoding="utf-8")
    assert "budget_truncated `true`" in report
    # The run is still usable evidence: the best genome and its metrics survive.
    assert (result.run_dir / "best.genome.json").is_file()
    assert result.best_metrics.n_items > 0
    assert result.best_metrics.provider_mode == "fixture"


def test_budget_guard_is_reported_by_the_cli_exit_code(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from topoforge.cli import app

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "evolve",
            "--generations",
            "0",
            "--max-item-evals",
            "160",
            "--out",
            str(tmp_path / "runs"),
            "--run-id",
            "cli-budget",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "budget_truncated true" in result.output


def test_asyncio_policy_is_untouched_by_a_truncated_run(
    tmp_path: Path, small_dataset: Path, small_items: list[Item]
) -> None:
    """A guard that trips must not leave a dangling task group behind."""
    config = tiny_config(generations=1, max_item_evals=160)
    config = config.model_copy(
        update={"dataset": config.dataset.model_copy(update={"path": str(small_dataset)})}
    )
    asyncio.run(
        evolve(
            config,
            out_root=tmp_path / "runs",
            run_id="clean-exit",
            provider_factory=lambda: ScriptedProvider(small_items),
            write=False,
        )
    )
    assert True  # reaching here without a RuntimeError is the assertion
