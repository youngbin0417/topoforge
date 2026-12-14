"""The emitted-service contract, exercised through the ASGI app (SPEC §7.3)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from tests.unit.runtime import helpers as h
from topoforge.runtime.provider import FixtureProvider
from topoforge.runtime.server import ServiceConfig, ServiceRuntime, create_app
from topoforge.runtime.spec import GraphSpec

OUTPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"final": h.ANSWER_SCHEMA},
    "required": ["final"],
    "additionalProperties": False,
}


def _service(
    tmp_path: Path, *, trace_dir: Path | None = None, auth: str | None = None
) -> ServiceRuntime:
    spec: GraphSpec = h.graph([h.llm("ask")], [], entry="ask", outputs={"final": "ask.data"})
    config = ServiceConfig(
        genome_id="g_test",
        version="0.1.0",
        deadline_ms=2_000,
        trace_dir=None if trace_dir is None else str(trace_dir),
        auth_token=auth,
        input_schema={
            "type": "object",
            "properties": {"context": {"type": "string"}},
            "required": ["context"],
            "additionalProperties": False,
        },
        output_schema=OUTPUT_SCHEMA,
        topology={"schema_version": 1, "genome_id": "g_test"},
    )
    return ServiceRuntime(
        config=config,
        graph=spec,
        provider=FixtureProvider(),
        model_policy={"small": "gpt-4.1-mini"},
    )


@asynccontextmanager
async def _client(service: ServiceRuntime) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app(service))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(_service(tmp_path)) as value:
        yield value


async def test_healthz_reports_genome_and_version(client: httpx.AsyncClient) -> None:
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "genome_id": "g_test", "version": "0.1.0"}


async def test_run_returns_output_trace_metrics_and_header(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    response = await client.post("/v1/run", json={"input": {"context": "hello"}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["output"]["final"]["answer"].startswith("fixture-")
    assert body["metrics"]["provider_mode"] == "fixture"
    assert body["trace"]["spans"][0]["node"] == "ask"
    assert response.headers["x-trace-id"].startswith("tr_")


async def test_run_writes_trace_jsonl(tmp_path: Path) -> None:
    trace_dir = tmp_path / "traces"
    async with _client(_service(tmp_path, trace_dir=trace_dir)) as client:
        response = await client.post(
            "/v1/run", json={"input": {"context": "hello"}, "trace_id": "tr_fixed"}
        )
        assert response.status_code == 200
    lines = (trace_dir / "tr_fixed.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines and json.loads(lines[0])["node"] == "ask"


async def test_run_rejects_invalid_input_with_422(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/run", json={"input": {"context": 5}})
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["type"].endswith("/invalid-input")
    assert "trace_id" in body


async def test_run_rejects_unknown_options_field(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/v1/run", json={"input": {"context": "x"}, "options": {"deadline_ms": 10, "x": 1}}
    )
    assert response.status_code == 422


async def test_run_returns_504_when_deadline_passes(tmp_path: Path) -> None:
    import asyncio

    from topoforge.runtime.provider import ChatRequest, ChatResponse

    class Slow(FixtureProvider):
        async def chat(self, req: ChatRequest) -> ChatResponse:
            await asyncio.sleep(0.3)
            return await super().chat(req)

    service = _service(tmp_path)
    service.provider = Slow()
    async with _client(service) as client:
        response = await client.post(
            "/v1/run", json={"input": {"context": "x"}, "options": {"deadline_ms": 50}}
        )
    assert response.status_code == 504
    body = response.json()
    assert body["type"].endswith("/deadline-exceeded")
    assert body["trace_id"] == response.headers["x-trace-id"]


async def test_run_returns_502_when_output_violates_its_schema(tmp_path: Path) -> None:
    spec = h.graph(
        [h.llm("ask", output_schema=None)], [], entry="ask", outputs={"final": "ask.data"}
    )
    config = ServiceConfig(
        genome_id="g_test",
        version="0.1.0",
        deadline_ms=2_000,
        output_schema=OUTPUT_SCHEMA,
    )
    service = ServiceRuntime(
        config=config,
        graph=spec,
        provider=FixtureProvider(),
        model_policy={"small": "gpt-4.1-mini"},
    )
    async with _client(service) as client:
        response = await client.post("/v1/run", json={"input": {"context": "x"}})
    assert response.status_code == 502
    assert response.json()["type"].endswith("/schema-violation")


async def test_run_requires_bearer_when_token_configured(tmp_path: Path) -> None:
    async with _client(_service(tmp_path, auth="secret-token")) as client:
        unauthorized = await client.post("/v1/run", json={"input": {"context": "x"}})
        assert unauthorized.status_code == 401
        authorized = await client.post(
            "/v1/run",
            json={"input": {"context": "x"}},
            headers={"authorization": "Bearer secret-token"},
        )
        assert authorized.status_code == 200


async def test_topology_and_metrics_endpoints(client: httpx.AsyncClient) -> None:
    topology = await client.get("/v1/topology")
    assert topology.status_code == 200
    assert topology.json()["genome_id"] == "g_test"
    await client.post("/v1/run", json={"input": {"context": "x"}})
    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    assert 'topoforge_requests_total{genome_id="g_test"} 1' in metrics.text
    assert "topoforge_latency_p95_ms" in metrics.text
