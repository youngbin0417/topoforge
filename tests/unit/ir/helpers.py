"""Shared builders for IR tests.

Kept out of conftest so tests can import them directly (`tests.unit.ir.helpers`).
"""

from __future__ import annotations

from typing import Any

from topoforge.ir import (
    ANY,
    STRING,
    Branch,
    Condition,
    Diagnostic,
    Edge,
    FanOutNode,
    Graph,
    JoinNode,
    LLMNode,
    PortRef,
    RouterNode,
    TopoType,
    VerifierNode,
    VerifierRule,
)

LOAN_OBJECT = TopoType(
    kind="object",
    required=("doc_type", "total"),
    fields={
        "doc_type": TopoType(kind="enum", values=("invoice", "contract")),
        "total": TopoType(kind="number"),
    },
)


def llm(
    node_id: str,
    *,
    inputs: dict[str, TopoType] | None = None,
    output_schema: TopoType | None = None,
    tier: str = "small",
    prompt: str = "do the task",
) -> LLMNode:
    return LLMNode(
        id=node_id,
        tier=tier,  # type: ignore[arg-type]
        system_prompt=prompt,
        inputs=inputs or {},
        output_schema=output_schema,
    )


def ref(target: str) -> PortRef:
    node, port = target.split(".", 1)
    return PortRef(node=node, port=port)


def edge(src: str, dst: str, *, when: str | None = None, loop_back: bool = False) -> Edge:
    return Edge(src=ref(src), dst=ref(dst), when=when, loop_back=loop_back)


def build_graph(
    nodes: list[Any],
    edges: list[Edge],
    *,
    entry: str,
    outputs: dict[str, str] | None = None,
    max_loop_iterations: int = 0,
) -> Graph:
    return Graph(
        nodes={node.id: node for node in nodes},
        edges=tuple(edges),
        entry=entry,
        outputs={name: ref(target) for name, target in (outputs or {}).items()},
        max_loop_iterations=max_loop_iterations,
    )


def codes(diagnostics: list[Diagnostic]) -> list[str]:
    return [d.code for d in diagnostics]


def errors(diagnostics: list[Diagnostic]) -> list[str]:
    return [d.code for d in diagnostics if d.severity == "error"]


def two_llm_graph() -> Graph:
    """SPEC §4.9 case 11: a normal two-node graph (entry -> llm -> llm)."""
    a = llm("first", inputs={"context": STRING})
    b = llm("second", inputs={"context": STRING})
    return build_graph(
        [a, b],
        [edge("first.text", "second.context")],
        entry="first",
        outputs={"final": "second.text"},
    )


def verified_graph() -> Graph:
    """seed:verified — llm with output_schema, then a schema verifier."""
    extract = llm("extract", inputs={"context": STRING}, output_schema=LOAN_OBJECT, tier="medium")
    check = VerifierNode(
        id="check",
        target_type=LOAN_OBJECT,
        inputs={"in": ANY},
        rules=(VerifierRule(rule_id="schema", kind="json_schema", json_schema=LOAN_OBJECT),),
    )
    return build_graph(
        [extract, check],
        [edge("extract.data", "check.in")],
        entry="extract",
        outputs={"final": "check.value"},
    )


def loop_graph(max_loop_iterations: int = 1) -> Graph:
    """draft -> gate(loop head) -> check -> (loop back to draft.context)."""
    draft = llm("draft", inputs={"context": STRING})
    gate = RouterNode(
        id="gate",
        inputs={"in": STRING},
        branches=(
            Branch(branch_id="ok", when=Condition(field="ok", op="eq", value=True)),
            Branch(branch_id="retry", when=Condition(field="ok", op="eq", value=False)),
        ),
        default_branch="retry",
        is_loop_head=True,
    )
    check = VerifierNode(
        id="check",
        target_type=STRING,
        inputs={"in": ANY},
        rules=(VerifierRule(rule_id="shape", kind="regex", pattern=".+"),),
    )
    return build_graph(
        [draft, gate, check],
        [
            edge("draft.text", "gate.in"),
            edge("gate.value", "check.in", when="ok"),
            edge("check.value", "draft.context", loop_back=True),
        ],
        entry="draft",
        outputs={"final": "check.value"},
        max_loop_iterations=max_loop_iterations,
    )


def fanout_join_graph(*, join_arity: int = 3, wired: int = 3) -> Graph:
    """seed -> fanout(3) -> join(vote) -> out. `wired` controls bound branches."""
    seed = llm("seed", inputs={"context": STRING})
    fan = FanOutNode(id="fan", inputs={"in": STRING}, branches=3)
    join = JoinNode(
        id="join",
        inputs={f"in_{i}": STRING for i in range(join_arity)},
        arity=join_arity,
        mode="vote",
    )
    edges = [edge("seed.text", "fan.in")]
    for i in range(wired):
        edges.append(edge(f"fan.out_{i}", f"join.in_{i}"))
    return build_graph(
        [seed, fan, join],
        edges,
        entry="seed",
        outputs={"final": "join.out"},
    )
