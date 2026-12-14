"""C-1 subtree crossover (SPEC §5.5).

Two parents may exchange a single-entry subgraph only when the cut points have the same
signature: ``(input ports and types, exit port and type, node count)``. Type-blind
recombination ("attach it and repair later") would create silent meaning changes, so a pair
without any matching signature simply does not cross.

The exit of a cluster is either an edge leaving the cluster or a graph output reference —
both are common in these topologies and both are rewired by name and type.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass

from ..ir import Edge, Graph, PortRef, TopologyGenome, TopoType
from .base import MutationContext, fresh_id, stamp

_Exit = tuple[str, str, str, str]  # kind ("edge"|"output"), node, port, destination


@dataclass(frozen=True)
class Cluster:
    """A single-entry subgraph that can be lifted out and put back somewhere else."""

    root: str
    members: tuple[str, ...]
    inputs: tuple[tuple[str, str], ...]  # (port, type json) of the root's input ports
    exit: _Exit
    size: int

    def signature(self) -> tuple[frozenset[tuple[str, str]], str, str, str, int]:
        kind, _, port, destination = self.exit
        return (frozenset(self.inputs), kind, port, destination, self.size)


def _type_key(value: TopoType) -> str:
    return json.dumps(value.model_dump(mode="json"), sort_keys=True)


def _reachable(graph: Graph, root: str) -> set[str]:
    seen = {root}
    queue = [root]
    while queue:
        current = queue.pop()
        for edge in graph.edges:
            if edge.src.node != current or edge.loop_back or edge.dst.node in seen:
                continue
            seen.add(edge.dst.node)
            queue.append(edge.dst.node)
    return seen


def clusters(graph: Graph) -> list[Cluster]:
    """Every cut point in ``graph`` that has exactly one entry and one exit."""
    found: list[Cluster] = []
    output_refs = {(ref.node, ref.port): name for name, ref in graph.outputs.items()}
    for root in sorted(graph.nodes):
        if root == graph.entry:
            continue
        members = _reachable(graph, root)
        if any(edge.loop_back for edge in graph.edges if edge.src.node in members):
            continue
        inbound = [edge for edge in graph.edges if edge.dst.node == root]
        if len(inbound) > 1:
            continue
        external_inbound = [
            edge
            for edge in graph.edges
            if edge.dst.node in members and edge.dst.node != root and edge.src.node not in members
        ]
        if external_inbound:
            continue
        exiting = [
            edge
            for edge in graph.edges
            if edge.src.node in members and edge.dst.node not in members
        ]
        terminal_outputs = [
            (node_id, port, output_refs[(node_id, port)])
            for node_id in sorted(members)
            for port in graph.nodes[node_id].outputs
            if (node_id, port) in output_refs
        ]
        if len(exiting) + len(terminal_outputs) != 1:
            continue
        if exiting:
            edge = exiting[0]
            if edge.when is not None or edge.loop_back:
                continue
            exit_spec: _Exit = ("edge", edge.src.node, edge.src.port, str(edge.dst))
        else:
            node_id, port, name = terminal_outputs[0]
            exit_spec = ("output", node_id, port, name)
        found.append(
            Cluster(
                root=root,
                members=tuple(sorted(members)),
                inputs=tuple(
                    sorted(
                        (port, _type_key(topo)) for port, topo in graph.nodes[root].inputs.items()
                    )
                ),
                exit=exit_spec,
                size=len(members),
            )
        )
    return found


def _clone_members(
    left: Graph, right: Graph, cluster: Cluster
) -> tuple[dict[str, str], dict[str, object], list[Edge]]:
    mapping: dict[str, str] = {}
    nodes: dict[str, object] = {}
    for old in cluster.members:
        target = fresh_id(left, old)
        mapping[old] = target
        nodes[target] = right.nodes[old].model_copy(update={"id": target})
    edges: list[Edge] = []
    for edge in right.edges:
        if edge.src.node in cluster.members and edge.dst.node in cluster.members:
            edges.append(
                Edge(
                    src=PortRef(node=mapping[edge.src.node], port=edge.src.port),
                    dst=PortRef(node=mapping[edge.dst.node], port=edge.dst.port),
                    loop_back=edge.loop_back,
                )
            )
    return mapping, nodes, edges


class SubtreeSwap:
    """C-1: replace one parent's cluster with the other parent's matching cluster."""

    name = "C-1.subtree_swap"

    def __call__(
        self,
        left: TopologyGenome,
        right: TopologyGenome,
        rng: random.Random,
        ctx: MutationContext,
    ) -> TopologyGenome | None:
        pairs = [
            (outer, inner)
            for outer in clusters(left.graph)
            for inner in clusters(right.graph)
            if outer.signature() == inner.signature()
        ]
        if not pairs:
            return None
        outer, inner = pairs[rng.randrange(len(pairs))]

        removed = set(outer.members)
        edges = [
            edge
            for edge in left.graph.edges
            if edge.src.node not in removed and edge.dst.node not in removed
        ]
        nodes: dict[str, object] = {
            key: value for key, value in left.graph.nodes.items() if key not in removed
        }
        mapping, cloned, cloned_edges = _clone_members(left.graph, right.graph, inner)
        nodes.update(cloned)
        edges.extend(cloned_edges)

        inbound = [edge for edge in left.graph.edges if edge.dst.node == outer.root]
        if inbound:
            edge = inbound[0]
            edges.append(
                Edge(
                    src=edge.src,
                    dst=PortRef(node=mapping[inner.root], port=edge.dst.port),
                    when=edge.when,
                )
            )
        kind, _outer_node, port, destination = outer.exit
        _, inner_node, _, _ = inner.exit
        outputs = dict(left.graph.outputs)
        if kind == "edge":
            edges.append(
                Edge(src=PortRef(node=mapping[inner_node], port=port), dst=_ref(destination))
            )
        else:
            outputs[destination] = PortRef(node=mapping[inner_node], port=port)

        graph = Graph.model_validate(
            {
                "nodes": nodes,
                "edges": edges,
                "entry": left.graph.entry,
                "outputs": outputs,
                "max_loop_iterations": left.graph.max_loop_iterations,
            }
        )
        origin = right.genome_id or right.content_hash()
        return stamp(
            left.model_copy(update={"graph": graph}), f"{self.name}:{outer.root}<-{origin}"
        )


def _ref(text: str) -> PortRef:
    node, _, port = text.partition(".")
    return PortRef(node=node, port=port)


CROSSOVERS: tuple[SubtreeSwap, ...] = (SubtreeSwap(),)

__all__ = ["CROSSOVERS", "Cluster", "SubtreeSwap", "clusters"]
