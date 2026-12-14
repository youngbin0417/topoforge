"""Compile-time static validation of a `Graph` (rules V-01..V-14, W-01..W-03).

`validate_graph` is the only public entry point. It is pure: no I/O, no environment,
no randomness. A mutation pipeline always validates a candidate and drops it on error,
recording the diagnostics under `runs/{run}/mutations_rejected.jsonl`.

W-02 (timeout budget) is deliberately absent here: the IR does not know the run's SLA
budget, so that check belongs to the emit preflight (SPEC §4.6, AGENTS §9.3).
"""

from __future__ import annotations

from .graph import Diagnostic, Edge, Graph
from .nodes import FanOutNode, JoinNode, ToolNode, VerifierNode
from .types import TopoType


def _outputs(graph: Graph, node_id: str) -> dict[str, TopoType]:
    node = graph.nodes.get(node_id)
    return {} if node is None else dict(node.outputs)


def _inputs(graph: Graph, node_id: str) -> dict[str, TopoType]:
    node = graph.nodes.get(node_id)
    return {} if node is None else dict(node.inputs)


def validate_graph(
    graph: Graph, *, tools: dict[str, tuple[TopoType, TopoType]] | None = None
) -> list[Diagnostic]:
    out: list[Diagnostic] = []
    tools = tools or {}
    add = out.append

    if graph.entry not in graph.nodes:
        add(
            Diagnostic(
                code="V-01",
                severity="error",
                message=f"entry node '{graph.entry}' does not exist",
            )
        )

    incoming: dict[tuple[str, str], list[Edge]] = {}
    for edge in graph.edges:
        src_ports = _outputs(graph, edge.src.node)
        dst_ports = _inputs(graph, edge.dst.node)
        if edge.src.node not in graph.nodes:
            add(
                Diagnostic(
                    code="V-02",
                    severity="error",
                    message=f"edge source node '{edge.src.node}' does not exist",
                    edge=(str(edge.src), str(edge.dst)),
                )
            )
            continue
        if edge.dst.node not in graph.nodes:
            add(
                Diagnostic(
                    code="V-02",
                    severity="error",
                    message=f"edge target node '{edge.dst.node}' does not exist",
                    edge=(str(edge.src), str(edge.dst)),
                )
            )
            continue
        if edge.src.port not in src_ports:
            add(
                Diagnostic(
                    code="V-02",
                    severity="error",
                    message=f"'{edge.src}' has no output port (has {sorted(src_ports)})",
                    edge=(str(edge.src), str(edge.dst)),
                )
            )
            continue
        if edge.dst.port not in dst_ports:
            add(
                Diagnostic(
                    code="V-02",
                    severity="error",
                    message=f"'{edge.dst}' has no input port (has {sorted(dst_ports)})",
                    edge=(str(edge.src), str(edge.dst)),
                )
            )
            continue
        ok, why = src_ports[edge.src.port].is_assignable_to(dst_ports[edge.dst.port])
        if not ok:
            add(
                Diagnostic(
                    code="V-04",
                    severity="error",
                    message=f"type mismatch {edge.src} -> {edge.dst}: {why}",
                    node=edge.dst.node,
                    edge=(str(edge.src), str(edge.dst)),
                )
            )
        incoming.setdefault((edge.dst.node, edge.dst.port), []).append(edge)
        if edge.when is not None:
            router = graph.nodes.get(edge.src.node)
            if router is None or router.kind != "router":
                add(
                    Diagnostic(
                        code="V-07",
                        severity="error",
                        message=f"edge gate '{edge.when}' is not sourced from a router",
                        edge=(str(edge.src), str(edge.dst)),
                    )
                )
            elif edge.when not in [b.branch_id for b in router.branches]:
                add(
                    Diagnostic(
                        code="V-07",
                        severity="error",
                        message=f"router '{router.id}' has no branch '{edge.when}'",
                        node=router.id,
                        edge=(str(edge.src), str(edge.dst)),
                    )
                )

    connected_out = {(e.src.node, e.src.port) for e in graph.edges}

    for node in graph.nodes.values():
        for port in node.inputs:
            if node.id == graph.entry:
                continue
            if (node.id, port) not in incoming:
                add(
                    Diagnostic(
                        code="V-03",
                        severity="error",
                        message=f"input '{node.id}.{port}' has no incoming edge",
                        node=node.id,
                    )
                )
        if node.kind == "fanout":
            assert isinstance(node, FanOutNode)
            for i in range(node.branches):
                if (node.id, f"out_{i}") not in connected_out:
                    add(
                        Diagnostic(
                            code="W-03",
                            severity="warning",
                            message=f"fanout '{node.id}' branch out_{i} is unconnected",
                            node=node.id,
                        )
                    )
        if node.kind == "llm" and node.output_schema is not None:
            sinks = [e.dst for e in graph.edges if e.src.node == node.id and e.src.port == "data"]
            leaked = [str(d) for d in sinks if graph.nodes[d.node].kind != "verifier"]
            direct = [n for n, r in graph.outputs.items() if r.node == node.id and r.port == "data"]
            if leaked or direct:
                add(
                    Diagnostic(
                        code="W-01",
                        severity="warning",
                        message=(
                            "structured output bypasses a verifier"
                            f" (sinks={leaked}, outputs={direct})"
                        ),
                        node=node.id,
                    )
                )
        if node.kind == "tool":
            assert isinstance(node, ToolNode)
            if node.tool.name not in tools:
                add(
                    Diagnostic(
                        code="V-09",
                        severity="error",
                        message=f"tool '{node.tool.name}' is not in the tool registry",
                        node=node.id,
                    )
                )
        if node.kind == "verifier":
            assert isinstance(node, VerifierNode)
            for rule in node.rules:
                if rule.kind == "json_schema" and rule.json_schema is None:
                    add(
                        Diagnostic(
                            code="V-14",
                            severity="error",
                            message=f"verifier rule '{rule.rule_id}' needs json_schema",
                            node=node.id,
                        )
                    )

    for (node_id, port), edges in incoming.items():
        node = graph.nodes[node_id]
        if node.kind == "join":
            continue
        if node.id == graph.entry:
            # entry inputs are bound from the API request; only loop edges may add writers
            if any(not e.loop_back for e in edges):
                add(
                    Diagnostic(
                        code="V-13",
                        severity="error",
                        message=f"entry input '{node_id}.{port}' is written by a non-loop edge",
                        node=node_id,
                    )
                )
            continue
        primary = [e for e in edges if not e.loop_back]
        if len(primary) > 1:
            add(
                Diagnostic(
                    code="V-13",
                    severity="error",
                    message=f"input '{node_id}.{port}' has {len(primary)} non-loop writers",
                    node=node_id,
                )
            )
        elif len(edges) > 1 and len(primary) == 0:
            add(
                Diagnostic(
                    code="V-13",
                    severity="error",
                    message=f"input '{node_id}.{port}' is written only by loop edges",
                    node=node_id,
                )
            )

    for node in graph.nodes.values():
        if node.kind == "join":
            assert isinstance(node, JoinNode)
            fan_in = [e for e in graph.edges if e.dst.node == node.id]
            if len(fan_in) != node.arity:
                add(
                    Diagnostic(
                        code="V-08",
                        severity="error",
                        message=(
                            f"join '{node.id}' arity {node.arity} but {len(fan_in)} inputs bound"
                        ),
                        node=node.id,
                    )
                )

    reachable = {graph.entry}
    changed = True
    while changed:
        changed = False
        for e in graph.edges:
            if e.src.node in reachable and e.dst.node not in reachable:
                reachable.add(e.dst.node)
                changed = True
    for node_id in graph.nodes:
        if node_id not in reachable:
            add(
                Diagnostic(
                    code="V-10",
                    severity="error",
                    message=f"node '{node_id}' is unreachable from entry",
                    node=node_id,
                )
            )

    for scc in _sccs(graph):
        if len(scc) < 2 and not _self_loop(graph, scc[0]):
            continue
        loop_heads = [
            n
            for n in scc
            if graph.nodes[n].kind == "router" and getattr(graph.nodes[n], "is_loop_head", False)
        ]
        if not loop_heads:
            add(
                Diagnostic(
                    code="V-06",
                    severity="error",
                    message=f"unguarded cycle among {sorted(scc)}",
                    node=sorted(scc)[0],
                )
            )
        elif graph.max_loop_iterations < 1:
            add(
                Diagnostic(
                    code="V-06",
                    severity="error",
                    message="graph has a loop but max_loop_iterations is 0",
                    node=loop_heads[0],
                )
            )

    for name, ref in graph.outputs.items():
        if ref.node not in graph.nodes or ref.port not in _outputs(graph, ref.node):
            add(
                Diagnostic(
                    code="V-11",
                    severity="error",
                    message=f"output '{name}' points at missing port {ref}",
                )
            )
    if not graph.outputs:
        add(Diagnostic(code="V-12", severity="error", message="graph declares no outputs"))

    return out


def _self_loop(graph: Graph, node_id: str) -> bool:
    return any(e.src.node == node_id and e.dst.node == node_id for e in graph.edges)


def _sccs(graph: Graph) -> list[list[str]]:
    """Tarjan SCC. A size-1 component with a self-loop counts as a cycle."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    result: list[list[str]] = []
    counter = [0]

    def strongconnect(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for e in graph.edges:
            if e.src.node != v:
                continue
            w = e.dst.node
            if w not in index:
                strongconnect(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            result.append(comp)

    for n in graph.nodes:
        if n not in index:
            strongconnect(n)
    return result


__all__ = ["validate_graph"]
