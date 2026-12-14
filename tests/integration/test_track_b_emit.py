"""Track B emission: the bundled tool passes the gate and answers in a live service.

T0 evidence only (AGENTS §6.1): these tests prove structure — the eight gate steps, a booting
service and a ``tool`` span that ran — never accuracy, latency or cost.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.conftest import _boot
from topoforge.emitter import emit
from topoforge.seeds import seed_b_search

GATE_STEPS = (
    "ruff",
    "ruff-format",
    "mypy-strict",
    "pytest",
    "dependencies",
    "boot",
    "contract-3",
    "real-run-5",
)

TOP_FORGE_IMPORT = re.compile(r"^\s*(?:from|import)\s+topoforge\b", re.MULTILINE)

INCIDENT_INPUT = {"in": "checkout-api disk full no space left on device"}


@pytest.fixture(scope="module")
def track_b_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("track_b_emit")
    emit(seed_b_search(), out, track="b", verify_gate=False)
    return out


@pytest.fixture(scope="module")
def track_b_service(track_b_tree: Path) -> Iterator[str]:
    yield from _boot(track_b_tree / "service")


@pytest.mark.slow
def test_track_b_emit_gate_passes_every_step_that_can_run(tmp_path: Path) -> None:
    result = emit(seed_b_search(), tmp_path / "gated", track="b", verify_gate=True)
    assert result.gate is not None
    checks = result.gate.checks
    assert tuple(check.name for check in checks) == GATE_STEPS
    runnable = [check for check in checks if check.name != "real-run-5"]
    failures = [(check.name, check.status, check.detail) for check in runnable]
    assert all(check.status == "pass" for check in runnable), failures
    # A skipped real run is not a pass: verification stays false (AGENTS §6.3).
    assert checks[-1].status == "skip"
    assert result.manifest["emit_verified"] is False
    assert result.manifest["checks"][0]["evidence"].endswith("gate/ruff.txt")


def test_emitted_track_b_tree_imports_neither_the_engine_nor_a_framework(
    track_b_tree: Path,
) -> None:
    offenders = [
        str(path)
        for path in (track_b_tree / "service").rglob("*.py")
        if TOP_FORGE_IMPORT.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    for framework in ("langgraph", "langchain"):
        assert not list((track_b_tree / "service").rglob(f"*{framework}*"))


def test_running_service_executes_the_bundled_tool(track_b_service: str) -> None:
    response = httpx.post(f"{track_b_service}/v1/run", json={"input": INCIDENT_INPUT}, timeout=30.0)
    assert response.status_code == 200, response.text
    spans = {span["node"]: span for span in response.json()["trace"]["spans"]}
    assert spans["search"]["kind"] == "tool"
    assert spans["search"]["status"] == "ok"


def test_running_service_still_answers_with_an_empty_query(track_b_service: str) -> None:
    """The tool must not fail a run when its query carries no known term."""
    response = httpx.post(f"{track_b_service}/v1/run", json={"input": {"in": ""}}, timeout=30.0)
    assert response.status_code == 200, response.text
    spans = {span["node"]: span for span in response.json()["trace"]["spans"]}
    assert spans["search"]["status"] == "ok"


def test_topology_still_declares_the_tool_node(track_b_service: str) -> None:
    response = httpx.get(f"{track_b_service}/v1/topology", timeout=5.0)
    assert response.status_code == 200
    nodes = response.json()["graph"]["nodes"]
    assert nodes["search"]["kind"] == "tool"
