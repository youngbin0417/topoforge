"""Graph and edge models: the wire between typed ports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .nodes import AnyNode, NodeId, PortName, PortRef


class Edge(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    src: PortRef
    dst: PortRef
    when: PortName | None = None  # gate on a RouterNode branch id
    loop_back: bool = False


class Graph(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    nodes: dict[NodeId, AnyNode]
    edges: tuple[Edge, ...] = ()
    entry: NodeId
    outputs: dict[PortName, PortRef]
    max_loop_iterations: int = Field(default=0, ge=0, le=10)


class Diagnostic(BaseModel):
    model_config = ConfigDict(frozen=True)
    code: str
    severity: Literal["error", "warning"]
    message: str
    node: str | None = None
    edge: tuple[str, str] | None = None


__all__ = ["Diagnostic", "Edge", "Graph"]
