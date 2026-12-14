"""Subprocess isolation for evaluation (SPEC §5.7).

An item is evaluated in a child process with its own working directory, a whitelisted
environment, an address-space limit and a CPU limit. The parent never trusts the child: a crash,
a timeout or unparsable output is a failed item (``status="harness_error"``), never a pass
(AGENTS §6.3).

What this does *not* do: it does not proxy the real provider's egress. Real-provider evaluation
still runs in-process, and a run that uses it says so (``report.md`` §6). Sandboxing a real call
needs the egress proxy of §5.7, which is not in this phase.

Only the fixture and simulated providers cross the process boundary; a provider object cannot be
serialized, and a job that asks for one is rejected.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..runtime.spec import GraphSpec

DEFAULT_MEMORY_MB = 1_536
SANDBOX_TOOLS: dict[str, str] = {"runbook_search": "runbook_search"}
_ALLOWED_ENV = (
    "PATH",
    "LANG",
    "LC_ALL",
    "TZ",
    "PYTHONPATH",
    "PYTHONDONTWRITEBYTECODE",
    "VIRTUAL_ENV",
)


@dataclass(frozen=True)
class SandboxJob:
    """One item's work, serialized so a child process can run it."""

    graph: Mapping[str, Any]
    payload: Mapping[str, Any]
    model_policy: Mapping[str, str]
    deadline_ms: int
    provider_mode: str
    track: str
    seed: int = 0
    memory_mb: int = DEFAULT_MEMORY_MB

    def as_dict(self) -> dict[str, Any]:
        return {
            "graph": dict(self.graph),
            "payload": dict(self.payload),
            "model_policy": dict(self.model_policy),
            "deadline_ms": self.deadline_ms,
            "provider_mode": self.provider_mode,
            "track": self.track,
            "seed": self.seed,
            "memory_mb": self.memory_mb,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> SandboxJob:
        return cls(
            graph=dict(payload["graph"]),
            payload=dict(payload["payload"]),
            model_policy={str(key): str(value) for key, value in payload["model_policy"].items()},
            deadline_ms=int(payload["deadline_ms"]),
            provider_mode=str(payload["provider_mode"]),
            track=str(payload["track"]),
            seed=int(payload.get("seed", 0)),
            memory_mb=int(payload.get("memory_mb", DEFAULT_MEMORY_MB)),
        )


@dataclass(frozen=True)
class SandboxResult:
    status: str  # ok | sandbox_error | timeout
    output: Mapping[str, Any]
    metrics: Mapping[str, Any]
    spans: tuple[Mapping[str, Any], ...] = ()
    error: str | None = None
    wall_ms: float = 0.0


def available() -> bool:
    """Resource limits and process isolation are POSIX features."""
    return sys.platform not in ("win32", "cygwin", "emscripten")


def _env(sandbox_dir: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key in _ALLOWED_ENV}
    env["HOME"] = str(sandbox_dir)
    env["TMPDIR"] = str(sandbox_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run(job: SandboxJob, *, sandbox_dir: Path, timeout_ms: int) -> SandboxResult:
    """Run one item in a child process under ``sandbox_dir``."""
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "topoforge.eval.worker"],
            input=json.dumps(job.as_dict(), ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=max(0.05, timeout_ms / 1000.0),
            cwd=sandbox_dir,
            env=_env(sandbox_dir),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(
            status="timeout",
            output={},
            metrics={},
            error=f"item exceeded {timeout_ms} ms in the sandbox",
            wall_ms=(time.perf_counter() - started) * 1000.0,
        )
    wall_ms = (time.perf_counter() - started) * 1000.0
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout).strip().splitlines()[-3:]
        return SandboxResult(
            status="sandbox_error",
            output={},
            metrics={},
            error=f"exit {completed.returncode}: {' | '.join(tail)}",
            wall_ms=wall_ms,
        )
    try:
        payload: dict[str, Any] = json.loads(completed.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        return SandboxResult(
            status="sandbox_error",
            output={},
            metrics={},
            error="child produced no parseable result",
            wall_ms=wall_ms,
        )
    if payload.get("status") != "ok":
        return SandboxResult(
            status="sandbox_error",
            output={},
            metrics={},
            error=str(payload.get("error", "child reported an error")),
            wall_ms=wall_ms,
        )
    return SandboxResult(
        status="ok",
        output=dict(payload.get("output", {})),
        metrics=dict(payload.get("metrics", {})),
        spans=tuple(payload.get("spans", ())),
        wall_ms=wall_ms,
    )


def job_for(
    graph: GraphSpec,
    payload: Mapping[str, Any],
    *,
    model_policy: Mapping[str, str],
    deadline_ms: int,
    provider_mode: str,
    track: str,
    seed: int = 0,
    memory_mb: int = DEFAULT_MEMORY_MB,
) -> SandboxJob:
    """Serialize a graph spec into a job; the child rebuilds the spec from this."""
    return SandboxJob(
        graph=graph_as_dict(graph),
        payload=payload,
        model_policy=model_policy,
        deadline_ms=deadline_ms,
        provider_mode=provider_mode,
        track=track,
        seed=seed,
        memory_mb=memory_mb,
    )


def graph_as_dict(graph: GraphSpec) -> dict[str, Any]:
    return {
        "nodes": [
            {
                "id": node.id,
                "kind": node.kind,
                "inputs": list(node.inputs),
                "timeout_ms": node.timeout_ms,
                "label": node.label,
                "tier": node.tier,
                "model_override": node.model_override,
                "system_prompt": node.system_prompt,
                "temperature": node.temperature,
                "max_output_tokens": node.max_output_tokens,
                "output_schema": node.output_schema,
                "tool_name": node.tool_name,
                "tool_kind": node.tool_kind,
                "payload_type": node.payload_type,
                "branches": [
                    {
                        "branch_id": branch.branch_id,
                        "when": {
                            "field": branch.when.field,
                            "op": branch.when.op,
                            "value": branch.when.value,
                        },
                        "terminal": branch.terminal,
                    }
                    for branch in node.branches
                ],
                "default_branch": node.default_branch,
                "is_loop_head": node.is_loop_head,
                "target_type": node.target_type,
                "rules": [
                    {
                        "rule_id": rule.rule_id,
                        "kind": rule.kind,
                        "json_schema": rule.json_schema,
                        "pattern": rule.pattern,
                        "field": rule.field,
                        "minimum": rule.minimum,
                        "maximum": rule.maximum,
                        "allowed": list(rule.allowed),
                        "rubric": rule.rubric,
                        "tier": rule.tier,
                    }
                    for rule in node.rules
                ],
                "threshold": node.threshold,
                "on_fail": node.on_fail,
                "branches_count": node.branches_count,
                "strategy": node.strategy,
                "variants": [
                    {
                        "label": variant.label,
                        "temperature_delta": variant.temperature_delta,
                        "tier_override": variant.tier_override,
                        "prompt_suffix": variant.prompt_suffix,
                    }
                    for variant in node.variants
                ],
                "arity": node.arity,
                "mode": node.mode,
                "quorum": node.quorum,
            }
            for node in graph.nodes
        ],
        "edges": [
            {
                "src": list(edge.src),
                "dst": list(edge.dst),
                "when": edge.when,
                "loop_back": edge.loop_back,
            }
            for edge in graph.edges
        ],
        "entry": graph.entry,
        "outputs": [list(item) for item in graph.outputs],
        "max_loop_iterations": graph.max_loop_iterations,
    }


def spans_as_dicts(spans: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(span) for span in spans]


__all__ = [
    "DEFAULT_MEMORY_MB",
    "SandboxJob",
    "SandboxResult",
    "available",
    "graph_as_dict",
    "job_for",
    "run",
    "spans_as_dicts",
]
