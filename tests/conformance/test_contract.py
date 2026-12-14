"""Emitted-service contract: endpoints, headers, problem+json (SPEC §7.3, AC-1.6)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

from topoforge.runtime.provider import synthesize
from topoforge.seeds import TRACK_A_LOAN

INPUT = {"context": "Invoice 2026-001 for 1,250,000 KRW from Hanbit Co."}
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"final": TRACK_A_LOAN.to_json_schema()},
    "required": ["final"],
    "additionalProperties": False,
}


def test_healthz_contract(emitted_service: str) -> None:
    response = httpx.get(f"{emitted_service}/healthz", timeout=5.0)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["genome_id"].startswith("g_")
    assert body["version"]


def test_run_three_times_with_trace_header(emitted_service: str) -> None:
    with httpx.Client(base_url=emitted_service, timeout=30.0) as client:
        for index in range(3):
            response = client.post("/v1/run", json={"input": INPUT, "trace_id": f"conf_{index}"})
            assert response.status_code == 200, response.text
            body = response.json()
            assert set(body) == {"output", "trace", "metrics"}
            assert response.headers["x-trace-id"] == f"conf_{index}"
            assert body["metrics"]["provider_mode"] == "fixture"
            assert body["trace"]["spans"][0]["node"] == "extract"


def test_run_output_matches_declared_schema(emitted_service: str) -> None:
    from topoforge.runtime.validate import validate_instance

    response = httpx.post(f"{emitted_service}/v1/run", json={"input": INPUT}, timeout=30.0)
    assert response.status_code == 200, response.text
    assert validate_instance(OUTPUT_SCHEMA, response.json()["output"]).ok


def test_deadline_returns_504_problem_json(slow_emitted_service: str) -> None:
    response = httpx.post(
        f"{slow_emitted_service}/v1/run",
        json={"input": INPUT, "options": {"deadline_ms": 20}},
        timeout=30.0,
    )
    assert response.status_code == 504
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"].endswith("/deadline-exceeded")
    assert body["status"] == 504
    assert body["trace_id"] == response.headers["x-trace-id"]


def test_invalid_input_returns_422_problem_json(emitted_service: str) -> None:
    response = httpx.post(
        f"{emitted_service}/v1/run", json={"input": {"context": 42}}, timeout=30.0
    )
    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/invalid-input")
    assert "context" in body["detail"]


def test_topology_is_the_genome(emitted_service: str) -> None:
    response = httpx.get(f"{emitted_service}/v1/topology", timeout=5.0)
    assert response.status_code == 200
    payload = response.json()
    assert payload["schema_version"] == 1
    assert payload["graph"]["entry"] == "extract"


def test_metrics_exposes_counters(emitted_service: str) -> None:
    httpx.post(f"{emitted_service}/v1/run", json={"input": INPUT}, timeout=30.0)
    response = httpx.get(f"{emitted_service}/metrics", timeout=5.0)
    assert response.status_code == 200
    assert "topoforge_requests_total" in response.text
    assert "topoforge_latency_p95_ms" in response.text


def test_emitted_tree_has_no_engine_import(emitted_tree: Path) -> None:
    pattern = re.compile(r"^\s*(?:from|import)\s+topoforge\b", re.MULTILINE)
    offenders = [
        str(path)
        for path in (emitted_tree / "service").rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    manifest = json.loads(
        (emitted_tree / "artifacts" / "emission_manifest.json").read_text(encoding="utf-8")
    )
    assert (
        manifest["genome_id"]
        == json.loads((emitted_tree / "artifacts" / "genome.json").read_text(encoding="utf-8"))[
            "genome_id"
        ]
    )


def test_synthesized_input_covers_the_request_schema() -> None:
    value = synthesize(
        {"type": "object", "properties": {"context": {"type": "string"}}, "required": ["context"]},
        1,
    )
    assert isinstance(value, dict)
