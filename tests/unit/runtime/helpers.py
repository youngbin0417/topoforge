"""Executable builders for runtime tests: graphs without touching the IR."""

from __future__ import annotations

from topoforge.runtime.spec import (
    Branch,
    Condition,
    EdgeSpec,
    GraphSpec,
    NodeSpec,
    Variant,
    VerifierRule,
)

ANSWER_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}


def llm(node_id: str, *, inputs: tuple[str, ...] = ("context",), **kwargs: object) -> NodeSpec:
    payload: dict[str, object] = {
        "id": node_id,
        "kind": "llm",
        "inputs": inputs,
        "system_prompt": f"prompt for {node_id}",
        "output_schema": ANSWER_SCHEMA,
    }
    payload.update(kwargs)
    return NodeSpec(**payload)  # type: ignore[arg-type]  # reason: kwargs are the typed fields


def tool(node_id: str, *, name: str = "echo", **kwargs: object) -> NodeSpec:
    payload: dict[str, object] = {
        "id": node_id,
        "kind": "tool",
        "inputs": ("args",),
        "tool_name": name,
    }
    payload.update(kwargs)
    return NodeSpec(**payload)  # type: ignore[arg-type]


def router(
    node_id: str, *, branches: tuple[Branch, ...], default: str, **kwargs: object
) -> NodeSpec:
    payload: dict[str, object] = {
        "id": node_id,
        "kind": "router",
        "inputs": ("in",),
        "payload_type": {},
        "branches": branches,
        "default_branch": default,
    }
    payload.update(kwargs)
    return NodeSpec(**payload)  # type: ignore[arg-type]


def verifier(node_id: str, *, rules: tuple[VerifierRule, ...], **kwargs: object) -> NodeSpec:
    payload: dict[str, object] = {
        "id": node_id,
        "kind": "verifier",
        "inputs": ("in",),
        "target_type": ANSWER_SCHEMA,
        "rules": rules,
    }
    payload.update(kwargs)
    return NodeSpec(**payload)  # type: ignore[arg-type]


def fanout(node_id: str, *, branches: int = 3, **kwargs: object) -> NodeSpec:
    payload: dict[str, object] = {
        "id": node_id,
        "kind": "fanout",
        "inputs": ("in",),
        "branches_count": branches,
    }
    payload.update(kwargs)
    return NodeSpec(**payload)  # type: ignore[arg-type]


def join(node_id: str, *, arity: int, mode: str = "vote", **kwargs: object) -> NodeSpec:
    payload: dict[str, object] = {
        "id": node_id,
        "kind": "join",
        "inputs": tuple(f"in_{index}" for index in range(arity)),
        "arity": arity,
        "mode": mode,
    }
    payload.update(kwargs)
    return NodeSpec(**payload)  # type: ignore[arg-type]


def edge(src: str, dst: str, *, when: str | None = None, loop_back: bool = False) -> EdgeSpec:
    src_node, src_port = src.split(".", 1)
    dst_node, dst_port = dst.split(".", 1)
    return EdgeSpec(
        src=(src_node, src_port), dst=(dst_node, dst_port), when=when, loop_back=loop_back
    )


def graph(
    nodes: list[NodeSpec],
    edges: list[EdgeSpec],
    *,
    entry: str,
    outputs: dict[str, str],
    max_loop_iterations: int = 0,
) -> GraphSpec:
    return GraphSpec(
        nodes=tuple(nodes),
        edges=tuple(edges),
        entry=entry,
        outputs=tuple(
            (name, target.split(".", 1)[0], target.split(".", 1)[1])
            for name, target in outputs.items()
        ),
        max_loop_iterations=max_loop_iterations,
    )


def branch(branch_id: str, *, field: str, op: str, value: object, terminal: bool = False) -> Branch:
    return Branch(
        branch_id=branch_id,
        when=Condition(field=field, op=op, value=value),
        terminal=terminal,
    )


def variant(label: str, **kwargs: object) -> Variant:
    return Variant(label=label, **kwargs)  # type: ignore[arg-type]
