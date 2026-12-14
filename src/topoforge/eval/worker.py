"""Run one evaluation item inside a limited child process (SPEC §5.7).

Started by :mod:`topoforge.eval.sandbox` as ``python -m topoforge.eval.worker``: one JSON job on
stdin, one JSON result on stdout, nothing else. The child sets its own limits before importing
anything heavy, so a runaway genome hits the limit instead of the host.

Exit codes: 0 with a JSON line on success (including a *reported* run error, which the parent
turns into a failed item), 2 when the job itself cannot be read.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping
from typing import Any

from ..benchmarks.track_b.runbooks import runbook_search_tool
from ..runtime.provider import Provider, provider_from_mode
from ..runtime.spec import (
    Branch,
    Condition,
    EdgeSpec,
    GraphSpec,
    NodeSpec,
    RetryPolicy,
    Variant,
    VerifierRule,
)
from ..runtime.tools import ToolRegistry, builtin_tools
from .sandbox import SandboxJob


def _limits(job: SandboxJob) -> None:
    """Address space and CPU: the two limits that stop a runaway evaluation."""
    try:
        import resource
    except ImportError:  # pragma: no cover - POSIX only
        return
    memory = job.memory_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    cpu = max(1, int(job.deadline_ms / 1000.0 * 2) + 1)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))


def _graph(payload: Mapping[str, Any]) -> GraphSpec:
    nodes = tuple(
        NodeSpec(
            id=node["id"],
            kind=node["kind"],
            inputs=tuple(node["inputs"]),
            timeout_ms=int(node["timeout_ms"]),
            label=str(node.get("label", "")),
            tier=str(node.get("tier", "small")),
            model_override=node.get("model_override"),
            system_prompt=str(node.get("system_prompt", "")),
            temperature=float(node.get("temperature", 0.0)),
            max_output_tokens=int(node.get("max_output_tokens", 1024)),
            output_schema=node.get("output_schema"),
            tool_name=node.get("tool_name"),
            tool_kind=str(node.get("tool_kind", "python")),
            retry=RetryPolicy(),
            payload_type=node.get("payload_type"),
            branches=tuple(
                Branch(
                    branch_id=branch["branch_id"],
                    when=Condition(
                        field=branch["when"]["field"],
                        op=branch["when"]["op"],
                        value=branch["when"]["value"],
                    ),
                    terminal=bool(branch.get("terminal", False)),
                )
                for branch in node.get("branches", ())
            ),
            default_branch=str(node.get("default_branch", "")),
            is_loop_head=bool(node.get("is_loop_head", False)),
            target_type=node.get("target_type"),
            rules=tuple(
                VerifierRule(
                    rule_id=rule["rule_id"],
                    kind=rule["kind"],
                    json_schema=rule.get("json_schema"),
                    pattern=rule.get("pattern"),
                    field=str(rule.get("field", "")),
                    minimum=rule.get("minimum"),
                    maximum=rule.get("maximum"),
                    allowed=tuple(rule.get("allowed", ())),
                    rubric=rule.get("rubric"),
                    tier=str(rule.get("tier", "small")),
                )
                for rule in node.get("rules", ())
            ),
            threshold=float(node.get("threshold", 1.0)),
            on_fail=str(node.get("on_fail", "reject")),
            branches_count=int(node.get("branches_count", 0)),
            strategy=str(node.get("strategy", "broadcast")),
            variants=tuple(
                Variant(
                    label=variant["label"],
                    temperature_delta=float(variant.get("temperature_delta", 0.0)),
                    tier_override=variant.get("tier_override"),
                    prompt_suffix=str(variant.get("prompt_suffix", "")),
                )
                for variant in node.get("variants", ())
            ),
            arity=int(node.get("arity", 0)),
            mode=str(node.get("mode", "vote")),
            quorum=node.get("quorum"),
        )
        for node in payload["nodes"]
    )
    return GraphSpec(
        nodes=nodes,
        edges=tuple(
            EdgeSpec(
                src=(edge["src"][0], edge["src"][1]),
                dst=(edge["dst"][0], edge["dst"][1]),
                when=edge.get("when"),
                loop_back=bool(edge.get("loop_back", False)),
            )
            for edge in payload["edges"]
        ),
        entry=str(payload["entry"]),
        outputs=tuple((item[0], item[1], item[2]) for item in payload["outputs"]),
        max_loop_iterations=int(payload.get("max_loop_iterations", 0)),
    )


def _tools(track: str) -> ToolRegistry:
    registry = builtin_tools()
    if track == "b":
        registry.register("runbook_search", runbook_search_tool)
    return registry


def _provider(job: SandboxJob) -> Provider:
    if job.provider_mode == "fixture":
        return provider_from_mode("fixture")
    if job.provider_mode == "simulated":
        from ..eval.simulated import SimulatedTriageProvider

        return SimulatedTriageProvider(seed=job.seed)
    raise ValueError(f"provider_mode '{job.provider_mode}' cannot cross a process boundary")


async def _run(job: SandboxJob) -> dict[str, Any]:
    from ..runtime.executor import Executor

    graph = _graph(job.graph)
    executor = Executor(
        graph,
        provider=_provider(job),
        tools=_tools(job.track),
        model_policy=dict(job.model_policy),
        deadline_ms=job.deadline_ms,
    )
    result = await executor.run(job.payload)
    return {
        "status": "ok",
        "output": result.output,
        "metrics": {
            "latency_ms": result.metrics.latency_ms,
            "cost_usd": result.metrics.cost_usd,
            "tokens_in": result.metrics.tokens_in,
            "tokens_out": result.metrics.tokens_out,
            "node_count": result.metrics.node_count,
            "loop_iterations": result.metrics.loop_iterations,
            "provider_mode": result.metrics.provider_mode,
        },
        "spans": [
            {
                "node": span.node,
                "kind": span.kind,
                "status": span.status,
                "latency_ms": span.latency_ms,
                "tokens_in": span.tokens_in,
                "tokens_out": span.tokens_out,
                "cost_usd": span.cost_usd,
                "error": span.error,
            }
            for span in result.trace
        ],
    }


def main() -> int:
    try:
        raw = sys.stdin.read()
        job = SandboxJob.from_dict(json.loads(raw))
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "error", "error": f"bad job: {type(exc).__name__}"}))
        return 2
    _limits(job)
    try:
        payload = asyncio.run(_run(job))
    except Exception as exc:  # boundary: the child reports, the parent decides
        payload = {"status": "error", "error": f"{type(exc).__name__}: {exc}".strip()}
    print(json.dumps(payload, ensure_ascii=False, default=str))
    return 0


__all__ = ["main"]


if __name__ == "__main__":
    raise SystemExit(main())
