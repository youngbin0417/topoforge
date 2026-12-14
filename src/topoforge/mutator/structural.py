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

``S-5.early_exit`` and ``S-7.decompose`` need a branch-merge node that the executor does not
have yet (a join cannot start when one of its branches was skipped), and ``S-6.add_retrieval``
needs the tool registry wired into evaluation. Shipping them now would produce graphs that
validate but silently change meaning, so they stay out of Phase 2 (see docs/plan).
"""

from __future__ import annotations

import random
from typing import ClassVar

from pydantic import ValidationError

from ..ir import (
    Edge,
    FanOutNode,
    Graph,
    JoinNode,
    LLMNode,
    PortRef,
    TopologyGenome,
    Variant,
    VerifierNode,
    VerifierRule,
)
from ..ir.types import ANY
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


STRUCTURAL_MUTATIONS: tuple[InsertVerifier, Parallelize, Prune, TierSwap] = (
    InsertVerifier(),
    Parallelize(),
    Prune(),
    TierSwap(),
)


__all__ = [
    "STRUCTURAL_MUTATIONS",
    "InsertVerifier",
    "Parallelize",
    "Prune",
    "TierSwap",
]
