"""Framework-free runtime description of one topology.

Nothing here imports TopoForge: emitted services copy this module, so a ``GraphSpec`` is the
contract between generated code and the copied executor. The engine builds a ``GraphSpec``
from the IR through :mod:`topoforge.runtime.ir_bridge`, which is never emitted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

NODE_KINDS = ("llm", "tool", "router", "verifier", "fanout", "join")


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 2
    backoff_ms: int = 200
    jitter: bool = True


@dataclass(frozen=True)
class Condition:
    field: str = ""
    op: str = "eq"
    value: Any = None


@dataclass(frozen=True)
class Branch:
    branch_id: str
    when: Condition
    terminal: bool = False


@dataclass(frozen=True)
class Variant:
    label: str
    temperature_delta: float = 0.0
    tier_override: str | None = None
    prompt_suffix: str = ""


@dataclass(frozen=True)
class VerifierRule:
    rule_id: str
    kind: str
    json_schema: dict[str, Any] | None = None
    pattern: str | None = None
    field: str = ""
    minimum: float | None = None
    maximum: float | None = None
    allowed: tuple[str, ...] = ()
    rubric: str | None = None
    tier: str = "small"


@dataclass(frozen=True)
class NodeSpec:
    """One node, flattened over the six kinds.

    A single dataclass keeps generated literals readable and the copied runtime small; each
    handler reads only the fields its kind declares (validated by ``validate_graph`` at compile
    time, so wrong fields never reach the executor).
    """

    id: str
    kind: str
    inputs: tuple[str, ...] = ()
    timeout_ms: int = 30_000
    label: str = ""
    # llm
    tier: str = "small"
    model_override: str | None = None
    system_prompt: str = ""
    temperature: float = 0.0
    max_output_tokens: int = 1024
    output_schema: dict[str, Any] | None = None
    # tool
    tool_name: str | None = None
    tool_kind: str = "python"
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    # router
    payload_type: dict[str, Any] | None = None
    branches: tuple[Branch, ...] = ()
    default_branch: str = ""
    is_loop_head: bool = False
    # verifier
    target_type: dict[str, Any] | None = None
    rules: tuple[VerifierRule, ...] = ()
    threshold: float = 1.0
    on_fail: str = "reject"
    # fanout
    branches_count: int = 0
    strategy: str = "broadcast"
    variants: tuple[Variant, ...] = ()
    # join
    arity: int = 0
    mode: str = "vote"
    quorum: int | None = None

    def outputs_ports(self) -> tuple[str, ...]:
        """Port names this node produces, mirroring the IR contract table (SPEC §4.3)."""
        if self.kind == "llm":
            return ("text", "data")
        if self.kind == "tool":
            return ("result", "ok")
        if self.kind == "router":
            return ("value", "route")
        if self.kind == "verifier":
            return ("value", "ok", "score", "issues")
        if self.kind == "fanout":
            return tuple(f"out_{index}" for index in range(self.branches_count))
        if self.kind == "join":
            return ("out", "agreement")
        return ()


@dataclass(frozen=True)
class EdgeSpec:
    src: tuple[str, str]
    dst: tuple[str, str]
    when: str | None = None
    loop_back: bool = False


@dataclass(frozen=True)
class GraphSpec:
    nodes: tuple[NodeSpec, ...]
    edges: tuple[EdgeSpec, ...]
    entry: str
    outputs: tuple[tuple[str, str, str], ...]  # (output name, node id, port name)
    max_loop_iterations: int = 0

    def node(self, node_id: str) -> NodeSpec:
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(node_id)

    def node_ids(self) -> tuple[str, ...]:
        return tuple(node.id for node in self.nodes)

    def incoming(self, node_id: str) -> tuple[EdgeSpec, ...]:
        return tuple(edge for edge in self.edges if edge.dst[0] == node_id)


__all__ = [
    "NODE_KINDS",
    "Branch",
    "Condition",
    "EdgeSpec",
    "GraphSpec",
    "NodeSpec",
    "RetryPolicy",
    "Variant",
    "VerifierRule",
]
