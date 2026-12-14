"""Engine-side conversion from the IR to the framework-free runtime spec.

This module is deliberately *not* copied into emitted services: it is the only place that
knows both worlds, so the emitted ``runtime`` package stays free of ``topoforge`` imports.
"""

from __future__ import annotations

from typing import Any

from ..ir.genome import TopologyGenome
from ..ir.graph import Graph
from ..ir.nodes import Branch as IrBranch
from ..ir.nodes import Condition as IrCondition
from ..ir.nodes import (
    FanOutNode,
    JoinNode,
    LLMNode,
    NodeBase,
    RouterNode,
    ToolNode,
    VerifierNode,
)
from ..ir.nodes import RetryPolicy as IrRetryPolicy
from ..ir.nodes import Variant as IrVariant
from ..ir.nodes import VerifierRule as IrVerifierRule
from .spec import (
    Branch,
    Condition,
    EdgeSpec,
    GraphSpec,
    NodeSpec,
    RetryPolicy,
    Variant,
    VerifierRule,
)


def _condition(condition: IrCondition) -> Condition:
    return Condition(field=condition.field, op=condition.op, value=condition.value)


def _branch(branch: IrBranch) -> Branch:
    return Branch(
        branch_id=branch.branch_id, when=_condition(branch.when), terminal=branch.terminal
    )


def _rule(rule: IrVerifierRule) -> VerifierRule:
    return VerifierRule(
        rule_id=rule.rule_id,
        kind=rule.kind,
        json_schema=rule.json_schema.to_json_schema() if rule.json_schema is not None else None,
        pattern=rule.pattern,
        field=rule.field,
        minimum=rule.minimum,
        maximum=rule.maximum,
        allowed=tuple(rule.allowed),
        rubric=rule.rubric,
        tier=rule.tier,
    )


def _variant(variant: IrVariant) -> Variant:
    return Variant(
        label=variant.label,
        temperature_delta=variant.temperature_delta,
        tier_override=variant.tier_override,
        prompt_suffix=variant.prompt_suffix,
    )


def _retry(policy: IrRetryPolicy) -> RetryPolicy:
    return RetryPolicy(
        max_attempts=policy.max_attempts, backoff_ms=policy.backoff_ms, jitter=policy.jitter
    )


def node_spec(node: NodeBase) -> NodeSpec:
    """Flatten any IR node into the runtime ``NodeSpec``."""
    common: dict[str, Any] = {
        "id": node.id,
        "inputs": tuple(node.inputs),
        "timeout_ms": node.timeout_ms,
        "label": node.label,
    }
    if isinstance(node, LLMNode):
        return NodeSpec(
            **common,
            kind="llm",
            tier=node.tier,
            model_override=node.model_override,
            system_prompt=node.system_prompt,
            temperature=node.temperature,
            max_output_tokens=node.max_output_tokens,
            output_schema=(
                node.output_schema.to_json_schema() if node.output_schema is not None else None
            ),
        )
    if isinstance(node, ToolNode):
        return NodeSpec(
            **common,
            kind="tool",
            tool_name=node.tool.name,
            tool_kind=node.tool.kind,
            retry=_retry(node.retry),
        )
    if isinstance(node, RouterNode):
        return NodeSpec(
            **common,
            kind="router",
            payload_type=node.payload_type.to_json_schema(),
            branches=tuple(_branch(branch) for branch in node.branches),
            default_branch=node.default_branch,
            is_loop_head=node.is_loop_head,
        )
    if isinstance(node, VerifierNode):
        return NodeSpec(
            **common,
            kind="verifier",
            target_type=node.target_type.to_json_schema(),
            rules=tuple(_rule(rule) for rule in node.rules),
            threshold=node.threshold,
            on_fail=node.on_fail,
        )
    if isinstance(node, FanOutNode):
        return NodeSpec(
            **common,
            kind="fanout",
            branches_count=node.branches,
            strategy=node.strategy,
            variants=tuple(_variant(variant) for variant in node.variants),
        )
    if isinstance(node, JoinNode):
        return NodeSpec(**common, kind="join", arity=node.arity, mode=node.mode, quorum=node.quorum)
    raise TypeError(f"unsupported node type {type(node).__name__}")


def graph_spec(graph: Graph) -> GraphSpec:
    return GraphSpec(
        nodes=tuple(node_spec(node) for node in graph.nodes.values()),
        edges=tuple(
            EdgeSpec(
                src=(edge.src.node, edge.src.port),
                dst=(edge.dst.node, edge.dst.port),
                when=edge.when,
                loop_back=edge.loop_back,
            )
            for edge in graph.edges
        ),
        entry=graph.entry,
        outputs=tuple((name, ref.node, ref.port) for name, ref in graph.outputs.items()),
        max_loop_iterations=graph.max_loop_iterations,
    )


def genome_spec(genome: TopologyGenome) -> GraphSpec:
    return graph_spec(genome.graph)


__all__ = ["genome_spec", "graph_spec", "node_spec"]
