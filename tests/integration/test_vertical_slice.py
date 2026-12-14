"""Vertical slice: IR → runtime execution → JIT emission → gate → running service.

Phase 1's claim is one working slice, so this test walks the whole path instead of testing
layers in isolation. The gate test is marked slow because it lints, types, tests and boots
the generated tree with real subprocesses.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from topoforge.emitter import emit
from topoforge.runtime.executor import Executor
from topoforge.runtime.ir_bridge import genome_spec
from topoforge.runtime.provider import FixtureProvider
from topoforge.seeds import seed_verified


def test_seed_runs_through_the_runtime() -> None:
    genome = seed_verified()
    executor = Executor(
        genome_spec(genome),
        provider=FixtureProvider(),
        model_policy=genome.model_policy.tiers,
        deadline_ms=10_000,
    )
    result = asyncio.run(executor.run({"context": "Invoice 1,250,000 KRW"}))
    assert result.output["final"]["doc_type"] in {
        "loan_application",
        "financial_statement",
        "guarantee",
        "covenant",
    }
    assert set(result.output["final"]) == {
        "doc_type",
        "borrower",
        "amounts",
        "covenants",
        "risk_flags",
    }
    assert result.metrics.provider_mode == "fixture"
    assert [span.node for span in result.trace] == ["extract", "check"]
    assert result.trace[1].status == "ok"


def test_emitted_service_answers_the_same_way_as_the_runtime(emitted_service: str) -> None:
    genome = seed_verified()
    executor = Executor(
        genome_spec(genome),
        provider=FixtureProvider(),
        model_policy=genome.model_policy.tiers,
        deadline_ms=10_000,
    )
    in_process = asyncio.run(executor.run({"context": "Invoice 1,250,000 KRW"}))
    response = httpx.post(
        f"{emitted_service}/v1/run",
        json={"input": {"context": "Invoice 1,250,000 KRW"}},
        timeout=30.0,
    )
    assert response.status_code == 200, response.text
    assert response.json()["output"] == in_process.output


@pytest.mark.slow
def test_emit_gate_passes_every_step_it_can_run(tmp_path: Path) -> None:
    result = emit(seed_verified(), tmp_path / "build", track="a", verify_gate=True)
    checks = {check["name"]: check for check in result.manifest["checks"]}
    assert set(checks) == {
        "ruff",
        "ruff-format",
        "mypy-strict",
        "pytest",
        "dependencies",
        "boot",
        "contract-3",
        "real-run-5",
    }
    for name in (
        "ruff",
        "ruff-format",
        "mypy-strict",
        "pytest",
        "dependencies",
        "boot",
        "contract-3",
    ):
        assert checks[name]["status"] == "pass", checks[name]
    assert checks["real-run-5"]["status"] in {"pass", "skip"}
    if checks["real-run-5"]["status"] == "skip":
        # No real key in CI: verification is honestly false, never assumed.
        assert result.manifest["emit_verified"] is False
    else:
        assert result.manifest["emit_verified"] is True
    manifest = json.loads(
        (tmp_path / "build" / "artifacts" / "emission_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["files"]
    assert (tmp_path / "build" / "EVAL_REPORT.md").is_file()


@pytest.mark.slow
def test_second_emission_has_the_same_code_hash(tmp_path: Path) -> None:
    first = emit(seed_verified(), tmp_path / "one", verify_gate=False)
    second = emit(seed_verified(), tmp_path / "two", verify_gate=False)
    assert first.manifest["code_hash"] == second.manifest["code_hash"]
