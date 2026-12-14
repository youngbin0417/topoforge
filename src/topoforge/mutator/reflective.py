"""Reflective mutation — R-1..R-4 (SPEC §5.4).

A structural operator changes shape and hopes; a reflective operator reads *why* items failed and
repairs the node the evidence points at. Four rules, each with a precondition, a cap and a
lineage entry that names the failure class and how many items carried it::

    R-1.prompt_patch:extract:unit_scale(7 items)
    R-2.schema_repair:extract:amounts:description
    R-3.structure_repair:extract:verifier:extract_check(12 items)
    R-4.context_augment:classify:runbook_search(9 items)

No evidence, no mutation. That is the property that separates this file from ``structural.py``:
an operator here returns ``None`` when ``MutationContext.evidence`` is empty or when the failure
class is one no rewrite can address.

Two modes feed the same operators:

``fixture``
    The correction sentence is a fixed, audited string (``CORRECTIONS``). Deterministic: the same
    evidence produces the same genome hash on any machine.

``real``
    The engine asks the provider for a correction first and passes it in
    ``MutationContext.reflection_hints[<failure class>]``. The operator still enforces the caps
    and the growth budget on whatever the model wrote, and falls back to the fixed sentence when
    the hint is missing or unusable — a model answer never reaches a prompt unchecked.
"""

from __future__ import annotations

import random
from collections.abc import Mapping

from pydantic import ValidationError

from ..ir import (
    Edge,
    FanOutNode,
    Graph,
    LLMNode,
    PortRef,
    ToolNode,
    ToolRef,
    TopologyGenome,
    TopoType,
    VerifierNode,
    VerifierRule,
)
from ..ir.types import ANY
from .base import MutationContext, fresh_id, rebuild, stamp
from .reflection import ReflectionEvidence

# A correction sentence has to fit the +20% budget of SPEC §5.4; on a short seed prompt a strict
# 20% is smaller than one sentence, so the budget has a floor of one sentence. The floor is the
# only deviation, and it never lets a prompt grow by more than one sentence per patch.
_PROMPT_FLOOR_CHARS = 180
MAX_PATCHES_PER_NODE = 3


def _child(genome: TopologyGenome, graph: Graph) -> TopologyGenome:
    return genome.model_copy(update={"graph": graph})


def _ops(genome: TopologyGenome) -> tuple[str, ...]:
    return genome.lineage.operators


def _op_count(genome: TopologyGenome, prefix: str) -> int:
    return sum(1 for operator in _ops(genome) if operator.startswith(prefix))


def _evidence(ctx: MutationContext) -> ReflectionEvidence | None:
    if ctx.evidence is None or ctx.evidence.is_empty():
        return None
    return ctx.evidence


def _prompt_budget(prompt: str, ctx: MutationContext) -> int:
    growth = max(0.0, ctx.max_prompt_growth)
    return max(int(len(prompt) * (1 + growth)), len(prompt) + _PROMPT_FLOOR_CHARS)


def scored_node(graph: Graph) -> str | None:
    """The node that produces the scored output (``final`` when declared, else the first)."""
    if not graph.outputs:
        return None
    name = "final" if "final" in graph.outputs else sorted(graph.outputs)[0]
    return graph.outputs[name].node


def scored_llm(graph: Graph) -> LLMNode | None:
    """Walk back from the scored output to the LLM whose answer is being judged."""
    start = scored_node(graph)
    if start is None:
        return None
    seen: set[str] = set()
    frontier = [start]
    while frontier:
        node_id = frontier.pop(0)
        if node_id in seen:
            continue
        seen.add(node_id)
        node = graph.nodes.get(node_id)
        if isinstance(node, LLMNode):
            return node
        for edge in graph.edges:
            if edge.dst.node == node_id and edge.src.node not in seen:
                frontier.append(edge.src.node)
    return None


def _single_consumer(graph: Graph, node_id: str, *, port: str = "data") -> Edge | None:
    edges = [edge for edge in graph.edges if edge.src.node == node_id and edge.src.port == port]
    return edges[0] if len(edges) == 1 else None


class PromptPatch:
    """R-1: append one correction sentence to the prompt of the node the failures point at."""

    name = "R-1.prompt_patch"
    CLASSES: tuple[str, ...] = ("unit_scale", "wrong_enum", "missing_field")
    CORRECTIONS: Mapping[str, str] = {
        "unit_scale": (
            "Copy every digit of every amount exactly as written, with its unit; never rescale."
        ),
        "wrong_enum": (
            "Answer enum fields with one of the allowed values only; never invent a new one."
        ),
        "missing_field": (
            "Return every required field; use null when the input does not state the value."
        ),
    }

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        evidence = _evidence(ctx)
        if evidence is None:
            return None
        failure_class = next((name for name in self.CLASSES if evidence.count(name)), None)
        if failure_class is None:
            return None
        node = scored_llm(genome.graph)
        if node is None:
            return None
        prefix = f"{self.name}:{node.id}:"
        if _op_count(genome, prefix) >= MAX_PATCHES_PER_NODE:
            return None
        correction = ctx.reflection_hints.get(failure_class) or self.CORRECTIONS[failure_class]
        correction = " ".join(correction.split())
        if not correction or correction in node.system_prompt:
            return None
        prompt = f"{node.system_prompt.rstrip()} {correction}"
        if len(prompt) > _prompt_budget(node.system_prompt, ctx):
            return None
        try:
            patched = LLMNode.model_validate({**node.model_dump(), "system_prompt": prompt})
        except ValidationError:
            return None
        nodes = {**genome.graph.nodes, node.id: patched}
        out = rebuild(genome.graph, nodes=nodes)
        count = evidence.count(failure_class)
        return stamp(_child(genome, out), f"{prefix}{failure_class}({count} items)")


class SchemaRepair:
    """R-2: describe the field that keeps failing, then relax what must be present."""

    name = "R-2.schema_repair"
    CLASSES: tuple[str, ...] = ("schema_invalid", "missing_field")

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        evidence = _evidence(ctx)
        if evidence is None or not evidence.count(*self.CLASSES):
            return None
        node = scored_llm(genome.graph)
        if node is None or node.output_schema is None or node.output_schema.kind != "object":
            return None
        schema = node.output_schema
        prefix = f"{self.name}:{node.id}:"

        for name in sorted(schema.fields):
            field_type = schema.fields[name]
            if field_type.description or _op_count(genome, f"{prefix}{name}:description"):
                continue
            described = field_type.model_copy(
                update={
                    "description": (
                        f"Value of '{name}'. Copy it from the source; null when the source does "
                        "not state it. Never infer it from another field."
                    )
                }
            )
            fields = {**schema.fields, name: described}
            updated = schema.model_copy(update={"fields": fields})
            return self._rebuild(genome, node, updated, f"{prefix}{name}:description")

        for name in sorted(schema.required):
            if _op_count(genome, f"{prefix}{name}:not_required"):
                continue
            if len(schema.required) <= 1:
                return None
            required = tuple(item for item in schema.required if item != name)
            updated = schema.model_copy(update={"required": required})
            return self._rebuild(genome, node, updated, f"{prefix}{name}:not_required")
        return None

    def _rebuild(
        self, genome: TopologyGenome, node: LLMNode, schema: TopoType, operator: str
    ) -> TopologyGenome:
        updated = LLMNode.model_validate({**node.model_dump(), "output_schema": schema})
        nodes = {**genome.graph.nodes, node.id: updated}
        out = rebuild(genome.graph, nodes=nodes)
        return stamp(_child(genome, out), operator)


class StructureRepair:
    """R-3: when schema violations repeat, judge them in the graph and repair once.

    SPEC §5.4 writes this as ``verifier + entry loop-back`` with ``on_fail="repair"``. This IR has
    no typed way to carry a retry back to a string entry (the loop-back edge would have to feed a
    boolean into ``context``), so the repair lives inside the verifier: one bounded repair call
    with the failing value and the rule messages, then the rules run again on the answer. The
    graph change is the verifier; the loop is the verifier's own one-shot retry.
    """

    name = "R-3.structure_repair"
    CLASSES: tuple[str, ...] = ("schema_invalid",)
    MIN_ITEMS = 3

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        evidence = _evidence(ctx)
        if evidence is None:
            return None
        count = evidence.count(*self.CLASSES)
        if count < self.MIN_ITEMS:
            return None
        node = scored_llm(genome.graph)
        if node is None or node.output_schema is None:
            return None
        consumer = _single_consumer(genome.graph, node.id)
        if consumer is None:
            return None
        target = genome.graph.nodes.get(consumer.dst.node)
        if isinstance(target, VerifierNode):
            if target.on_fail == "repair":
                return None  # already repairing: a second flag buys nothing
            updated = VerifierNode.model_validate({**target.model_dump(), "on_fail": "repair"})
            nodes = {**genome.graph.nodes, target.id: updated}
            out = rebuild(genome.graph, nodes=nodes)
            return stamp(
                _child(genome, out), f"{self.name}:{node.id}:repair:{target.id}({count} items)"
            )
        schema = node.output_schema
        rules = [VerifierRule(rule_id="schema", kind="json_schema", json_schema=schema)]
        if schema.kind == "object" and schema.required:
            rules.append(
                VerifierRule(
                    rule_id="required", kind="required_fields", allowed=tuple(schema.required)
                )
            )
        verifier_id = fresh_id(genome.graph, f"{node.id}_repair")
        verifier = VerifierNode(
            id=verifier_id,
            label=f"Repair {node.id}",
            timeout_ms=2_000,
            target_type=schema,
            inputs={"in": ANY},
            rules=tuple(rules),
            threshold=1.0,
            on_fail="repair",
        )
        edges: list[Edge] = []
        for edge in genome.graph.edges:
            if edge is consumer:
                edges.append(
                    Edge(
                        src=edge.src,
                        dst=PortRef(node=verifier_id, port="in"),
                        when=edge.when,
                        loop_back=edge.loop_back,
                    )
                )
                edges.append(Edge(src=PortRef(node=verifier_id, port="value"), dst=consumer.dst))
            else:
                edges.append(edge)
        out = rebuild(
            genome.graph, nodes={**genome.graph.nodes, verifier_id: verifier}, edges=tuple(edges)
        )
        return stamp(
            _child(genome, out), f"{self.name}:{node.id}:verifier:{verifier_id}({count} items)"
        )


class ContextAugment:
    """R-4: when the answer lacks a fact, fetch it — one retrieval tool in front of the model."""

    name = "R-4.context_augment"
    CLASSES: tuple[str, ...] = ("context_insufficient", "hallucinated_value")
    TOOL_HINTS: tuple[str, ...] = ("search", "retrieve", "runbook")

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        evidence = _evidence(ctx)
        if evidence is None:
            return None
        count = evidence.count(*self.CLASSES)
        if count == 0:
            return None
        tool_name = next(
            (name for name in sorted(ctx.tools) if any(hint in name for hint in self.TOOL_HINTS)),
            None,
        )
        if tool_name is None:
            return None
        node = scored_llm(genome.graph)
        if node is None or "retrieved" in node.inputs:
            return None
        prefix = f"{self.name}:{node.id}:"
        if _op_count(genome, prefix):
            return None
        inbound = [
            edge for edge in genome.graph.edges if edge.dst.node == node.id and not edge.loop_back
        ]
        if len(inbound) > 1 or len(node.inputs) != 1:
            return None
        input_port = next(iter(node.inputs))
        tool_id = fresh_id(genome.graph, f"{tool_name}_node")
        tool = ToolNode(
            id=tool_id,
            label=f"Retrieve ({tool_name})",
            timeout_ms=1_000,
            inputs={"args": node.inputs[input_port]},
            tool=ToolRef(name=tool_name),
        )
        note = "Use the retrieved excerpts in the `retrieved` input as the only source for ids."
        prompt = node.system_prompt
        if len(prompt) + len(note) <= _prompt_budget(prompt, ctx):
            prompt = f"{prompt.rstrip()} {note}"
        patched = LLMNode.model_validate(
            {
                **node.model_dump(),
                "system_prompt": prompt,
                "inputs": {**node.inputs, "retrieved": ANY},
            }
        )
        edges = list(genome.graph.edges)
        entry = genome.graph.entry
        nodes = {**genome.graph.nodes, node.id: patched, tool_id: tool}
        if inbound:
            edges.append(
                Edge(
                    src=inbound[0].src,
                    dst=PortRef(node=tool_id, port="args"),
                    when=inbound[0].when,
                )
            )
        else:
            # The model is the entry: one broadcast node in front feeds both the model and the
            # tool, because a second entry node cannot exist in this IR.
            fan_id = fresh_id(genome.graph, "fetch")
            nodes[fan_id] = FanOutNode(
                id=fan_id,
                label="Fan out to retrieval",
                branches=2,
                strategy="broadcast",
                timeout_ms=100,
                inputs={"in": node.inputs[input_port]},
            )
            edges.append(
                Edge(src=PortRef(node=fan_id, port="out_0"), dst=PortRef(node=tool_id, port="args"))
            )
            edges.append(
                Edge(
                    src=PortRef(node=fan_id, port="out_1"),
                    dst=PortRef(node=node.id, port=input_port),
                )
            )
            entry = fan_id
        edges.append(
            Edge(
                src=PortRef(node=tool_id, port="result"),
                dst=PortRef(node=node.id, port="retrieved"),
            )
        )
        out = rebuild(genome.graph, nodes=nodes, edges=tuple(edges), entry=entry)
        return stamp(_child(genome, out), f"{prefix}{tool_name}({count} items)")


REFLECTIVE_MUTATIONS: tuple[PromptPatch, SchemaRepair, StructureRepair, ContextAugment] = (
    PromptPatch(),
    SchemaRepair(),
    StructureRepair(),
    ContextAugment(),
)


__all__ = [
    "REFLECTIVE_MUTATIONS",
    "ContextAugment",
    "PromptPatch",
    "SchemaRepair",
    "StructureRepair",
    "scored_llm",
    "scored_node",
]
