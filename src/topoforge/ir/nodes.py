"""The six node kinds of the TopoForge IR.

Every value a node consumes or produces lives on a named, typed port. Nodes never read
each other's state: the only channel is an edge (`graph.Edge`).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .types import ANY, BOOLEAN, NUMBER, STRING, TopoType

NodeId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
PortName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
ModelTier = Literal["nano", "small", "medium", "large"]


class PortRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    node: NodeId
    port: PortName

    def __str__(self) -> str:
        return f"{self.node}.{self.port}"


class RetryPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    max_attempts: int = Field(default=2, ge=1, le=5)
    backoff_ms: int = Field(default=200, ge=0, le=30_000)
    jitter: bool = True


class ToolRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["python", "mcp"] = "python"
    name: Annotated[str, Field(pattern=r"^[a-z0-9_.-]{1,64}$")]
    version: str = "0.1.0"


class NodeBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: NodeId
    label: str = ""
    timeout_ms: int = Field(default=30_000, ge=50, le=600_000)
    inputs: dict[PortName, TopoType] = Field(default_factory=dict)

    @property
    def outputs(self) -> dict[str, TopoType]:
        return {}


class LLMNode(NodeBase):
    kind: Literal["llm"] = "llm"
    tier: ModelTier = "small"
    model_override: str | None = None
    system_prompt: str = Field(min_length=1, max_length=20_000)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int = Field(default=1024, ge=16, le=32_000)
    output_schema: TopoType | None = None

    @model_validator(mode="after")
    def _check_schema(self) -> LLMNode:
        if self.output_schema is not None and self.output_schema.kind not in ("object", "array"):
            raise ValueError("output_schema must be an object or array type")
        if self.output_schema is not None and self.tier == "nano":
            raise ValueError("structured output requires tier >= small")
        return self

    @property
    def outputs(self) -> dict[str, TopoType]:
        return {"text": STRING, "data": self.output_schema or ANY}


class ToolNode(NodeBase):
    kind: Literal["tool"] = "tool"
    tool: ToolRef
    timeout_ms: int = 5_000
    retry: RetryPolicy = Field(default_factory=RetryPolicy)

    @property
    def outputs(self) -> dict[str, TopoType]:
        return {"result": ANY, "ok": BOOLEAN}


class Condition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    field: str = Field(default="", max_length=128)
    op: Literal["eq", "ne", "in", "lt", "lte", "gt", "gte", "exists", "matches"] = "eq"
    value: Any | None = None


class Branch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    branch_id: PortName
    when: Condition
    terminal: bool = False


class RouterNode(NodeBase):
    kind: Literal["router"] = "router"
    payload_type: TopoType = ANY
    branches: tuple[Branch, ...] = Field(min_length=2, max_length=8)
    default_branch: PortName
    is_loop_head: bool = False

    @model_validator(mode="after")
    def _check_branches(self) -> RouterNode:
        ids = [b.branch_id for b in self.branches]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate branch_id")
        if self.default_branch not in ids:
            raise ValueError("default_branch must name one of branches")
        return self

    @property
    def outputs(self) -> dict[str, TopoType]:
        return {
            "value": self.payload_type,
            "route": TopoType(kind="enum", values=tuple(b.branch_id for b in self.branches)),
        }


class VerifierRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rule_id: PortName
    kind: Literal[
        "json_schema",
        "regex",
        "required_fields",
        "numeric_range",
        "enum_membership",
        "rubric_llm",
    ]
    json_schema: TopoType | None = None
    pattern: str | None = None
    field: str = ""
    minimum: float | None = None
    maximum: float | None = None
    allowed: tuple[str, ...] = ()
    rubric: str | None = None
    tier: ModelTier = "small"


class VerifierNode(NodeBase):
    kind: Literal["verifier"] = "verifier"
    target_type: TopoType
    rules: tuple[VerifierRule, ...] = Field(min_length=1, max_length=16)
    threshold: float = Field(default=1.0, ge=0.0, le=1.0)
    on_fail: Literal["reject", "repair", "fallback"] = "reject"

    @property
    def outputs(self) -> dict[str, TopoType]:
        return {
            "value": self.target_type,
            "ok": BOOLEAN,
            "score": NUMBER,
            "issues": TopoType(kind="array", items=STRING),
        }


class Variant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    label: PortName
    temperature_delta: float = Field(default=0.0, ge=-1.0, le=1.0)
    tier_override: ModelTier | None = None
    prompt_suffix: str = Field(default="", max_length=500)


class FanOutNode(NodeBase):
    kind: Literal["fanout"] = "fanout"
    branches: int = Field(default=3, ge=2, le=8)
    strategy: Literal["broadcast", "partition"] = "broadcast"
    variants: tuple[Variant, ...] = ()

    @model_validator(mode="after")
    def _check_variants(self) -> FanOutNode:
        if self.variants and len(self.variants) != self.branches:
            raise ValueError("variants length must equal branches")
        return self

    @property
    def outputs(self) -> dict[str, TopoType]:
        item = self.inputs.get("in", ANY)
        return {f"out_{i}": item for i in range(self.branches)}


class JoinNode(NodeBase):
    kind: Literal["join"] = "join"
    arity: int = Field(default=3, ge=2, le=8)
    mode: Literal["vote", "merge", "first_ok", "quorum"] = "vote"
    quorum: int | None = None

    @model_validator(mode="after")
    def _check_quorum(self) -> JoinNode:
        if self.mode == "quorum" and (self.quorum is None or not 2 <= self.quorum <= self.arity):
            raise ValueError("quorum mode needs 2 <= quorum <= arity")
        return self

    @property
    def outputs(self) -> dict[str, TopoType]:
        return {
            "out": self.inputs.get("in_0", ANY),
            "agreement": NUMBER,
        }


AnyNode = Annotated[
    LLMNode | ToolNode | RouterNode | VerifierNode | FanOutNode | JoinNode,
    Field(discriminator="kind"),
]

__all__ = [
    "AnyNode",
    "Branch",
    "Condition",
    "FanOutNode",
    "JoinNode",
    "LLMNode",
    "ModelTier",
    "NodeBase",
    "NodeId",
    "PortName",
    "PortRef",
    "RetryPolicy",
    "RouterNode",
    "ToolNode",
    "ToolRef",
    "Variant",
    "VerifierNode",
    "VerifierRule",
]
