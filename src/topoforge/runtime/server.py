"""FastAPI factory shared by the engine and every emitted service (SPEC §7.3).

Endpoints: ``/healthz``, ``/v1/run``, ``/v1/topology``, ``/metrics``.
Failures use RFC 9457 ``application/problem+json`` and every response carries ``x-trace-id``.
A deadline breach is 504; a response that violates its declared schema is 502, because the
model, not the caller, broke the contract.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .deadline import (
    BudgetExceeded,
    CycleGuardError,
    DeadlineExceeded,
    NodeExecutionError,
)
from .executor import Executor, RunResult
from .provider import Provider
from .spec import GraphSpec
from .tools import ToolRegistry
from .validate import validate_instance

PROBLEM_BASE = "https://topoforge.dev/errors"


@dataclass(frozen=True)
class ServiceConfig:
    genome_id: str
    version: str
    deadline_ms: int = 30_000
    max_cost_usd_per_run: float | None = None
    trace_dir: str | None = None
    auth_token: str | None = None
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    topology: dict[str, Any] = field(default_factory=dict)


class MetricsStore:
    """Request counters for ``/metrics`` (Prometheus text, nearest-rank p95)."""

    def __init__(self, window: int = 500) -> None:
        self.requests = 0
        self.errors = 0
        self.cost_usd = 0.0
        self._latencies: deque[float] = deque(maxlen=window)

    def observe(self, latency_ms: float, cost_usd: float, *, error: bool = False) -> None:
        self.requests += 1
        if error:
            self.errors += 1
        self.cost_usd += cost_usd
        self._latencies.append(latency_ms)

    def p95(self) -> float:
        if not self._latencies:
            return 0.0
        ordered = sorted(self._latencies)
        index = max(0, -(-95 * len(ordered) // 100) - 1)
        return ordered[index]

    def prometheus(self, genome_id: str) -> str:
        return (
            "# HELP topoforge_requests_total Run requests served.\n"
            "# TYPE topoforge_requests_total counter\n"
            f'topoforge_requests_total{{genome_id="{genome_id}"}} {self.requests}\n'
            "# HELP topoforge_errors_total Run requests that ended in an error response.\n"
            "# TYPE topoforge_errors_total counter\n"
            f'topoforge_errors_total{{genome_id="{genome_id}"}} {self.errors}\n'
            "# HELP topoforge_latency_p95_ms Nearest-rank p95 of served requests.\n"
            "# TYPE topoforge_latency_p95_ms gauge\n"
            f'topoforge_latency_p95_ms{{genome_id="{genome_id}"}} {self.p95():.3f}\n'
            "# HELP topoforge_cost_usd_total Sum of reported model cost.\n"
            "# TYPE topoforge_cost_usd_total counter\n"
            f'topoforge_cost_usd_total{{genome_id="{genome_id}"}} {self.cost_usd:.6f}\n'
        )


class ServiceRuntime:
    """One service: a graph, a provider, and the counters that describe them."""

    def __init__(
        self,
        *,
        config: ServiceConfig,
        graph: GraphSpec,
        provider: Provider,
        model_policy: Mapping[str, str] | None = None,
        tools: ToolRegistry | None = None,
    ) -> None:
        self.config = config
        self.graph = graph
        self.provider = provider
        self.model_policy = dict(model_policy or {})
        # ``None`` means the built-ins only; a service that bundles a tool passes its registry.
        self.tools = tools
        self.metrics = MetricsStore()

    def build_executor(self, deadline_ms: int | None = None) -> Executor:
        return Executor(
            self.graph,
            provider=self.provider,
            tools=self.tools,
            model_policy=self.model_policy,
            deadline_ms=self.config.deadline_ms if deadline_ms is None else deadline_ms,
            cost_budget_usd=self.config.max_cost_usd_per_run,
        )

    async def run(self, payload: Mapping[str, Any], *, deadline_ms: int | None = None) -> RunResult:
        executor = self.build_executor(deadline_ms)
        return await executor.run(payload)

    def write_trace(self, trace_id: str, result: RunResult) -> None:
        if not self.config.trace_dir:
            return
        directory = Path(self.config.trace_dir)
        directory.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(
                {
                    "trace_id": trace_id,
                    "node": span.node,
                    "kind": span.kind,
                    "status": span.status,
                    "latency_ms": round(span.latency_ms, 3),
                    "tokens_in": span.tokens_in,
                    "tokens_out": span.tokens_out,
                    "cost_usd": span.cost_usd,
                    "error": span.error,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            for span in result.trace
        ]
        (directory / f"{trace_id}.jsonl").write_text(
            "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8"
        )

    async def aclose(self) -> None:
        await self.provider.aclose()


class RunOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    deadline_ms: int | None = Field(default=None, ge=1, le=600_000)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = None
    options: RunOptions = Field(default_factory=RunOptions)


class RunMetricsOut(BaseModel):
    latency_ms: float
    cost_usd: float
    tokens_in: int
    tokens_out: int
    provider_mode: str


class RunResponse(BaseModel):
    output: dict[str, Any]
    trace: dict[str, Any]
    metrics: RunMetricsOut


def _problem(status: int, code: str, detail: str, trace_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "type": f"{PROBLEM_BASE}/{code}",
            "title": code.replace("-", " ").title(),
            "status": status,
            "detail": detail,
            "trace_id": trace_id,
        },
        media_type="application/problem+json",
        headers={"x-trace-id": trace_id},
    )


def create_app(service: ServiceRuntime) -> FastAPI:
    app = FastAPI(
        title="TopoForge emitted service",
        version=service.config.version,
        docs_url=None,
        redoc_url=None,
    )
    config = service.config

    def authorized(request: Request) -> bool:
        if config.auth_token is None:
            return True
        return request.headers.get("authorization") == f"Bearer {config.auth_token}"

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "genome_id": config.genome_id, "version": config.version}

    @app.get("/v1/topology")
    async def topology() -> dict[str, Any]:
        return config.topology

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(
            content=service.metrics.prometheus(config.genome_id),
            media_type="text/plain; version=0.0.4",
        )

    @app.post("/v1/run", response_model=None)
    async def run(
        request: Request, body: RunRequest, response: Response
    ) -> RunResponse | JSONResponse:
        trace_id = body.trace_id or f"tr_{uuid4().hex[:12]}"
        response.headers["x-trace-id"] = trace_id
        if not authorized(request):
            return _problem(401, "unauthorized", "missing or invalid bearer token", trace_id)
        started = time.perf_counter()
        if config.input_schema is not None:
            outcome = validate_instance(config.input_schema, body.input)
            if not outcome.ok:
                service.metrics.observe(0.0, 0.0, error=True)
                return _problem(422, "invalid-input", "; ".join(outcome.errors), trace_id)
        try:
            result = await service.run(
                body.input,
                deadline_ms=None if body.options.deadline_ms is None else body.options.deadline_ms,
            )
        except DeadlineExceeded as exc:
            service.metrics.observe((time.perf_counter() - started) * 1000.0, 0.0, error=True)
            return _problem(504, "deadline-exceeded", str(exc), trace_id)
        except (NodeExecutionError, CycleGuardError) as exc:
            service.metrics.observe((time.perf_counter() - started) * 1000.0, 0.0, error=True)
            return _problem(500, "execution-failed", str(exc), trace_id)
        except BudgetExceeded as exc:
            service.metrics.observe((time.perf_counter() - started) * 1000.0, 0.0, error=True)
            return _problem(500, "budget-exceeded", str(exc), trace_id)
        service.metrics.observe(result.metrics.latency_ms, result.metrics.cost_usd)
        service.write_trace(trace_id, result)
        if config.output_schema is not None:
            outcome = validate_instance(config.output_schema, result.output)
            if not outcome.ok:
                return _problem(502, "schema-violation", "; ".join(outcome.errors), trace_id)
        return RunResponse(
            output=result.output,
            trace={
                "trace_id": trace_id,
                "spans": [
                    {
                        "node": span.node,
                        "kind": span.kind,
                        "status": span.status,
                        "latency_ms": round(span.latency_ms, 3),
                        "tokens_in": span.tokens_in,
                        "tokens_out": span.tokens_out,
                        "cost_usd": span.cost_usd,
                        "error": span.error,
                    }
                    for span in result.trace
                ],
                "failed_nodes": list(result.failed_nodes),
            },
            metrics=RunMetricsOut(
                latency_ms=round(result.metrics.latency_ms, 3),
                cost_usd=result.metrics.cost_usd,
                tokens_in=result.metrics.tokens_in,
                tokens_out=result.metrics.tokens_out,
                provider_mode=result.metrics.provider_mode,
            ),
        )

    return app


__all__ = [
    "MetricsStore",
    "RunMetricsOut",
    "RunOptions",
    "RunRequest",
    "RunResponse",
    "ServiceConfig",
    "ServiceRuntime",
    "create_app",
]
