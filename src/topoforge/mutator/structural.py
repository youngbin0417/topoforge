"""Structural mutation operators (SPEC §5.3).

Each operator is a pure function of (genome, rng, context). It returns ``None`` when its
precondition does not hold, never an exception. The four shipped here are the ones the
runtime can actually honour today:

* ``S-1.insert_verifier`` — put a verifier on a structured-output edge, generating the
  ``json_schema`` rule (and ``required_fields`` when the schema names required fields).
* ``S-2.parallelize`` — replace one LLM call with ``fanout(n) → n copies → join(vote)``,
  carrying a temperature delta per branch so the vote has something to disagree about.
* ``S-3.prune`` — drop a redundant verifier in a chain, or a node that reaches no output.
* ``S-4.tier_swap`` — move one LLM node one rung up or down the model ladder.

``S-5.early_exit`` and ``S-7.decompose`` arrived in Phase 3, once the executor could merge a
router's branches (a merge join now fires on one arriving branch). ``S-6.add_retrieval`` needs
the benchmark's retrieval tool in the evaluation registry; it ships with Track B's runbook
search and stays a reflective operator (R-4) rather than a blind structural one.
"""

from __future__ import annotations

import random
from typing import ClassVar

from pydantic import ValidationError

from ..ir import (
    Branch,
    Condition,
    Edge,
    FanOutNode,
    Graph,
    JoinNode,
    LLMNode,
    PortRef,
    RouterNode,
    TopologyGenome,
    TopoType,
    Variant,
    VerifierNode,
    VerifierRule,
)
from ..ir.types import ANY, STRING
from .base import MutationContext, fresh_id, rebuild, stamp


def _child(genome: TopologyGenome, graph: Graph) -> TopologyGenome:
    return genome.model_copy(update={"graph": graph})


class InsertVerifier:
    """S-1: validate an LLM's structured output before its consumer sees it."""

    name = "S-1.insert_verifier"

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        graph = genome.graph
        candidates: list[tuple[LLMNode, Edge]] = []
        for node in graph.nodes.values():
            if not isinstance(node, LLMNode) or node.output_schema is None:
                continue
            for edge in graph.edges:
                if edge.src.node == node.id and edge.src.port == "data" and not edge.loop_back:
                    candidates.append((node, edge))
        if not candidates:
            return None
        producer, edge = candidates[rng.randrange(len(candidates))]
        schema = producer.output_schema
        if schema is None:  # pragma: no cover - filtered above; keeps the type narrow
            return None

        verifier_id = fresh_id(graph, f"{producer.id}_check")
        rules = [VerifierRule(rule_id="schema", kind="json_schema", json_schema=schema)]
        if schema.kind == "object" and schema.required:
            rules.append(
                VerifierRule(
                    rule_id="required", kind="required_fields", allowed=tuple(schema.required)
                )
            )
        verifier = VerifierNode(
            id=verifier_id,
            label=f"Verify {producer.id}",
            timeout_ms=500,
            target_type=schema,
            inputs={"in": ANY},
            rules=tuple(rules),
        )

        edges: list[Edge] = []
        for current in graph.edges:
            if current is edge:
                edges.append(
                    Edge(
                        src=current.src,
                        dst=PortRef(node=verifier_id, port="in"),
                        when=current.when,
                        loop_back=current.loop_back,
                    )
                )
                edges.append(Edge(src=PortRef(node=verifier_id, port="value"), dst=current.dst))
            else:
                edges.append(current)
        out = rebuild(
            graph,
            nodes={**graph.nodes, verifier_id: verifier},
            edges=tuple(edges),
        )
        if any(ref.node == producer.id for ref in out.outputs.values()):
            # A direct output reference would bypass the new verifier; that is not a no-op,
            # it is a different structure. Leave it to C-1/rewiring instead of guessing.
            return None
        return stamp(_child(genome, out), f"{self.name}:{verifier_id}")


class Parallelize:
    """S-2: turn one LLM call into a fanout/vote panel."""

    name = "S-2.parallelize"

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        graph = genome.graph
        choices: list[tuple[LLMNode, Edge, Edge | None, str]] = []
        for node in graph.nodes.values():
            if not isinstance(node, LLMNode) or len(node.inputs) != 1:
                continue
            consumers = [
                edge for edge in graph.edges if edge.src.node == node.id and edge.src.port == "data"
            ]
            inbound = [edge for edge in graph.edges if edge.dst.node == node.id]
            if len(consumers) != 1 or len(inbound) > 1 or any(e.loop_back for e in inbound):
                continue
            port = next(iter(node.inputs))
            choices.append((node, consumers[0], inbound[0] if inbound else None, port))
        if not choices:
            return None
        node, consumer, incoming, input_port = choices[rng.randrange(len(choices))]

        branches = 2 + rng.randrange(2)
        data_type = node.outputs["data"]
        fan_id = fresh_id(graph, f"{node.id}_fan")
        join_id = fresh_id(graph, f"{node.id}_join")
        replicas = [node]
        for index in range(1, branches):
            replica_id = fresh_id(graph, f"{node.id}_b{index}")
            replicas.append(
                node.model_copy(update={"id": replica_id, "label": f"{node.label} #{index}"})
            )

        fan = FanOutNode(
            id=fan_id,
            label="Broadcast",
            branches=branches,
            inputs={"in": node.inputs[input_port]},
            variants=tuple(
                Variant(label=f"v{index}", temperature_delta=round(0.2 * index, 2))
                for index in range(branches)
            ),
        )
        vote = JoinNode(
            id=join_id,
            label="Vote",
            arity=branches,
            mode="vote",
            timeout_ms=2_000,
            inputs={f"in_{index}": data_type for index in range(branches)},
        )

        edges: list[Edge] = [
            current
            for current in graph.edges
            if current is not consumer and current is not incoming
        ]
        if incoming is not None:
            edges.append(
                Edge(
                    src=incoming.src,
                    dst=PortRef(node=fan_id, port="in"),
                    when=incoming.when,
                    loop_back=incoming.loop_back,
                )
            )
        for index, replica in enumerate(replicas):
            edges.append(
                Edge(
                    src=PortRef(node=fan_id, port=f"out_{index}"),
                    dst=PortRef(node=replica.id, port=input_port),
                )
            )
            edges.append(
                Edge(
                    src=PortRef(node=replica.id, port="data"),
                    dst=PortRef(node=join_id, port=f"in_{index}"),
                )
            )
        edges.append(
            Edge(
                src=PortRef(node=join_id, port="out"),
                dst=consumer.dst,
                when=consumer.when,
                loop_back=consumer.loop_back,
            )
        )
        nodes = {**graph.nodes, fan_id: fan, join_id: vote}
        for replica in replicas[1:]:
            nodes[replica.id] = replica
        out = rebuild(
            graph,
            nodes=nodes,
            edges=tuple(edges),
            entry=graph.entry if incoming is not None else fan_id,
        )
        return stamp(_child(genome, out), f"{self.name}:{join_id}x{branches}")


class Prune:
    """S-3: remove a redundant verifier chain or a node that contributes to no output."""

    name = "S-3.prune"

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        graph = genome.graph
        chain: list[tuple[VerifierNode, Edge, Edge, VerifierNode]] = []
        for edge in graph.edges:
            source = graph.nodes.get(edge.src.node)
            target = graph.nodes.get(edge.dst.node)
            if not (isinstance(source, VerifierNode) and isinstance(target, VerifierNode)):
                continue
            if edge.src.port != "value" or edge.dst.port != "in":
                continue
            produced = [e for e in graph.edges if e.src.node == source.id]
            consumed = [e for e in graph.edges if e.dst.node == source.id]
            if len(produced) != 1 or len(consumed) != 1 or consumed[0].dst.port != "in":
                continue
            if source.id == graph.entry or any(
                ref.node == source.id for ref in graph.outputs.values()
            ):
                continue
            chain.append((source, consumed[0], edge, target))

        needed = _ancestors_of_outputs(graph)
        dead = [
            node_id for node_id in graph.nodes if node_id not in needed and node_id != graph.entry
        ]

        options = len(chain) + len(dead)
        if options == 0:
            return None
        pick = rng.randrange(options)
        if pick < len(chain):
            source, incoming, chained, target = chain[pick]
            edges: list[Edge] = []
            for current in graph.edges:
                if current is incoming:
                    edges.append(
                        Edge(
                            src=current.src,
                            dst=PortRef(node=target.id, port="in"),
                            when=current.when,
                            loop_back=current.loop_back,
                        )
                    )
                elif (
                    current is chained
                    or current.src.node == source.id
                    or current.dst.node == source.id
                ):
                    continue
                else:
                    edges.append(current)
            nodes = {key: value for key, value in graph.nodes.items() if key != source.id}
            out = rebuild(graph, nodes=nodes, edges=tuple(edges))
            return stamp(_child(genome, out), f"{self.name}:{source.id}")

        victim = dead[pick - len(chain)]
        kept: tuple[Edge, ...] = tuple(
            edge for edge in graph.edges if edge.src.node != victim and edge.dst.node != victim
        )
        nodes = {key: value for key, value in graph.nodes.items() if key != victim}
        out = rebuild(graph, nodes=nodes, edges=kept)
        return stamp(_child(genome, out), f"{self.name}:{victim}")


class TierSwap:
    """S-4: move one LLM node one rung up or down the model ladder."""

    name = "S-4.tier_swap"
    LADDER: ClassVar[tuple[str, ...]] = ("nano", "small", "medium", "large")

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        models = [node for node in genome.graph.nodes.values() if isinstance(node, LLMNode)]
        if not models:
            return None
        node = models[rng.randrange(len(models))]
        index = self.LADDER.index(node.tier)
        step = rng.choice((-1, 1))
        target = index + step
        if not 0 <= target < len(self.LADDER):
            target = index - step
        if not 0 <= target < len(self.LADDER):
            return None
        try:
            shifted = LLMNode.model_validate({**node.model_dump(), "tier": self.LADDER[target]})
        except ValidationError:
            return None
        nodes = {**genome.graph.nodes, node.id: shifted}
        out = rebuild(genome.graph, nodes=nodes)
        return stamp(_child(genome, out), f"{self.name}:{node.id}:{shifted.tier}")


class EarlyExit:
    """S-5: a deterministic router before the model, with a cheap and a full path.

    The router decides on the *rendered input* itself (``field=""`` resolves to the payload),
    so no domain field is assumed: short inputs take the model one rung down the ladder and long
    ones take the full model. Both branches converge on a merge join. The predicate is a
    decidable length test, not a model judgement — a router never calls an LLM (SPEC §4.3).
    """

    name = "S-5.early_exit"
    LADDER: ClassVar[tuple[str, ...]] = ("nano", "small", "medium", "large")
    # Inputs up to this many characters are "short": the cheap branch answers them.
    SHORT_INPUT_CHARS: ClassVar[int] = 6_000

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        graph = genome.graph
        model = graph.nodes.get(graph.entry)
        if not isinstance(model, LLMNode) or model.output_schema is None:
            return None
        if list(model.inputs) != ["context"] or model.inputs["context"].kind != "string":
            return None
        index = self.LADDER.index(model.tier)
        if index < 2:  # medium/large only: the cheap branch must actually be cheaper
            return None
        consumers = [
            edge for edge in graph.edges if edge.src.node == model.id and edge.src.port == "data"
        ]
        if len(consumers) != 1 or consumers[0].loop_back:
            return None
        if any(edge.dst.node == model.id for edge in graph.edges):
            return None

        cheap_id = fresh_id(graph, f"{model.id}_cheap")
        router_id = fresh_id(graph, "route")
        merge_id = fresh_id(graph, f"{model.id}_merge")
        schema = model.output_schema
        cheap = model.model_copy(
            update={
                "id": cheap_id,
                "label": f"{model.label or model.id} (short input)",
                "tier": self.LADDER[index - 1],
            }
        )
        router = RouterNode(
            id=router_id,
            label="Short input?",
            timeout_ms=100,
            payload_type=STRING,
            inputs={"in": STRING},
            branches=(
                Branch(
                    branch_id="short",
                    when=Condition(
                        field="", op="matches", value=rf"\A[\s\S]{{0,{self.SHORT_INPUT_CHARS}}}\Z"
                    ),
                ),
                Branch(branch_id="full", when=Condition(field="", op="exists")),
            ),
            default_branch="full",
        )
        merge = JoinNode(
            id=merge_id,
            label="Merge early exit",
            arity=2,
            mode="merge",
            timeout_ms=2_000,
            inputs={"in_0": schema, "in_1": schema},
        )
        edges: list[Edge] = [
            Edge(
                src=PortRef(node=router_id, port="value"),
                dst=PortRef(node=model.id, port="context"),
                when="full",
            ),
            Edge(
                src=PortRef(node=router_id, port="value"),
                dst=PortRef(node=cheap_id, port="context"),
                when="short",
            ),
            Edge(src=PortRef(node=model.id, port="data"), dst=PortRef(node=merge_id, port="in_0")),
            Edge(src=PortRef(node=cheap_id, port="data"), dst=PortRef(node=merge_id, port="in_1")),
            Edge(src=PortRef(node=merge_id, port="out"), dst=consumers[0].dst),
        ]
        nodes: dict[str, object] = {
            **graph.nodes,
            cheap_id: cheap,
            router_id: router,
            merge_id: merge,
        }
        out = rebuild(graph, nodes=nodes, edges=tuple(edges), entry=router_id)
        return stamp(_child(genome, out), f"{self.name}:{router_id}:{cheap.tier}")


class Decompose:
    """S-7: split one multi-field extraction into two nodes and merge the results.

    The split is by the schema's own field list, so it is deterministic and the two halves are
    disjoint: a deep merge of the two answers reconstructs the object the consumer expected.
    The merged value reaches a consumer whose port is ``any`` (the verifier of the pipeline)
    because half-schemas are not assignable to the full schema; the verifier then judges the
    merged object against the whole schema.
    """

    name = "S-7.decompose"
    MIN_FIELDS: ClassVar[int] = 3
    SPLIT_HINT: ClassVar[str] = "\nExtract only these fields: {fields}. Return JSON with only them."

    def __call__(
        self, genome: TopologyGenome, rng: random.Random, ctx: MutationContext
    ) -> TopologyGenome | None:
        graph = genome.graph
        choices: list[tuple[LLMNode, Edge, dict[str, TopoType]]] = []
        for node in graph.nodes.values():
            if not isinstance(node, LLMNode) or node.output_schema is None:
                continue
            schema = node.output_schema
            if schema.kind != "object" or len(schema.fields) < self.MIN_FIELDS:
                continue
            consumers = [
                edge for edge in graph.edges if edge.src.node == node.id and edge.src.port == "data"
            ]
            if len(consumers) != 1:
                continue
            target = graph.nodes.get(consumers[0].dst.node)
            if target is None or target.inputs.get(consumers[0].dst.port) is None:
                continue
            if target.inputs[consumers[0].dst.port].kind != "any":
                continue
            choices.append((node, consumers[0], schema.fields))
        if not choices:
            return None
        node, consumer, fields = choices[rng.randrange(len(choices))]
        whole = node.output_schema
        if whole is None:  # pragma: no cover - filtered above; keeps the type narrow
            return None
        names = sorted(fields)
        cut = max(1, len(names) // 2)
        groups = (names[:cut], names[cut:])
        if not all(groups):
            return None

        inbound = [edge for edge in graph.edges if edge.dst.node == node.id and not edge.loop_back]
        if len(inbound) > 1:
            return None
        if any(edge.src.node == node.id for edge in graph.edges if edge.loop_back):
            return None
        is_entry = graph.entry == node.id
        if is_entry and len(node.inputs) != 1:
            # Two entry nodes cannot exist: an entry's ports are bound from the request, so a
            # split entry needs one broadcast node in front of both halves.
            return None

        half_ids = (fresh_id(graph, f"{node.id}_a"), fresh_id(graph, f"{node.id}_b"))
        merge_id = fresh_id(graph, f"{node.id}_merge")
        nodes: dict[str, object] = {
            key: value for key, value in graph.nodes.items() if key != node.id
        }
        edges: list[Edge] = [
            edge for edge in graph.edges if edge is not consumer and edge not in inbound
        ]
        entry = graph.entry
        if is_entry:
            port = next(iter(node.inputs))
            fan_id = fresh_id(graph, "split")
            nodes[fan_id] = FanOutNode(
                id=fan_id,
                label="Split fields",
                branches=2,
                strategy="broadcast",
                timeout_ms=100,
                inputs={"in": node.inputs[port]},
            )
            entry = fan_id
        for index, (half_id, group) in enumerate(zip(half_ids, groups, strict=True)):
            hint = self.SPLIT_HINT.format(fields=", ".join(group))
            prompt = node.system_prompt
            # The half schema already constrains the answer; the hint is a bonus that is kept
            # only when it fits the prompt-growth budget (SPEC §5.3 `max_prompt_growth`).
            if len(prompt) + len(hint) <= len(node.system_prompt) * (1 + ctx.max_prompt_growth):
                prompt = f"{prompt}{hint}"
            half_schema = TopoType(
                kind="object",
                fields={name: fields[name] for name in group},
                required=tuple(name for name in whole.required if name in group),
                open=whole.open,
            )
            half = node.model_copy(
                update={
                    "id": half_id,
                    "label": f"{node.label or node.id} ({group[0]}..)",
                    "system_prompt": prompt,
                    "output_schema": half_schema,
                    "max_output_tokens": max(256, node.max_output_tokens // 2),
                }
            )
            nodes[half_id] = half
            if is_entry:
                edges.append(
                    Edge(
                        src=PortRef(node=entry, port=f"out_{index}"),
                        dst=PortRef(node=half_id, port=next(iter(node.inputs))),
                    )
                )
                continue
            for source in inbound:
                edges.append(
                    Edge(
                        src=source.src,
                        dst=PortRef(node=half_id, port=source.dst.port),
                        when=source.when,
                    )
                )
        merge = JoinNode(
            id=merge_id,
            label="Merge fields",
            arity=2,
            mode="merge",
            timeout_ms=1_000,
            inputs={f"in_{index}": ANY for index in range(2)},
        )
        nodes[merge_id] = merge
        for index, half_id in enumerate(half_ids):
            edges.append(
                Edge(
                    src=PortRef(node=half_id, port="data"),
                    dst=PortRef(node=merge_id, port=f"in_{index}"),
                )
            )
        edges.append(Edge(src=PortRef(node=merge_id, port="out"), dst=consumer.dst))
        out = rebuild(graph, nodes=nodes, edges=tuple(edges), entry=entry)
        return stamp(_child(genome, out), f"{self.name}:{node.id}->{merge_id}")


def _ancestors_of_outputs(graph: Graph) -> set[str]:
    needed: set[str] = {ref.node for ref in graph.outputs.values()}
    changed = True
    while changed:
        changed = False
        for edge in graph.edges:
            if edge.dst.node in needed and edge.src.node not in needed:
                needed.add(edge.src.node)
                changed = True
    return needed


STRUCTURAL_MUTATIONS: tuple[InsertVerifier, Parallelize, Prune, TierSwap, EarlyExit, Decompose] = (
    InsertVerifier(),
    Parallelize(),
    Prune(),
    TierSwap(),
    EarlyExit(),
    Decompose(),
)


__all__ = [
    "STRUCTURAL_MUTATIONS",
    "Decompose",
    "EarlyExit",
    "InsertVerifier",
    "Parallelize",
    "Prune",
    "TierSwap",
]
