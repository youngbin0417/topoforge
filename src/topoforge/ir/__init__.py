"""Typed DAG IR: type lattice, six node kinds, graph, genome, static validation.

`ir` is the root of the dependency graph: it imports only stdlib and pydantic.
"""

from __future__ import annotations

from .genome import BudgetSpec, Lineage, ModelPolicy, TopologyGenome
from .graph import Diagnostic, Edge, Graph
from .nodes import (
    AnyNode,
    Branch,
    Condition,
    FanOutNode,
    JoinNode,
    LLMNode,
    ModelTier,
    NodeBase,
    NodeId,
    PortName,
    PortRef,
    RetryPolicy,
    RouterNode,
    ToolNode,
    ToolRef,
    Variant,
    VerifierNode,
    VerifierRule,
)
from .types import ANY, BOOLEAN, NUMBER, STRING, TopoType, TypeKind
from .validate import validate_graph

__all__ = [
    "ANY",
    "BOOLEAN",
    "NUMBER",
    "STRING",
    "AnyNode",
    "Branch",
    "BudgetSpec",
    "Condition",
    "Diagnostic",
    "Edge",
    "FanOutNode",
    "Graph",
    "JoinNode",
    "LLMNode",
    "Lineage",
    "ModelPolicy",
    "ModelTier",
    "NodeBase",
    "NodeId",
    "PortName",
    "PortRef",
    "RetryPolicy",
    "RouterNode",
    "ToolNode",
    "ToolRef",
    "TopoType",
    "TopologyGenome",
    "TypeKind",
    "Variant",
    "VerifierNode",
    "VerifierRule",
    "validate_graph",
]
