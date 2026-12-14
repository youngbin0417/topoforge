"""Per-item evaluation records (SPEC §5.4 trace, §5.7 failure accounting).

A failed item is never dropped from the average: a sandbox/engine failure is a failed item
with ``status="harness_error"`` (AGENTS §6.3). ``failure_class`` is assigned by a deterministic
rule, never by a model, so a trace cannot be argued with.

Failed items also carry the node spans of their run (``spans``), which is the input reflective
mutation reads (SPEC §5.4). A span holds ids, status, timing, tokens and cost — no prompt and no
document text — so a trace stays safe to keep in a public artifact.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

ItemStatus = Literal["ok", "harness_error"]

FAILURE_CLASSES: tuple[str, ...] = (
    "schema_invalid",
    "missing_field",
    "hallucinated_value",
    "unit_scale",
    "wrong_enum",
    "reasoning_depth",
    "context_insufficient",
    "disagreement",
    "harness_error",
    "unclassified",
)


@dataclass(frozen=True)
class SpanRecord:
    """One node's slice of a run, content-free (SPEC §5.4 ``spans``)."""

    node: str
    kind: str
    status: str
    latency_ms: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SpanRecord:
        return cls(
            node=str(payload["node"]),
            kind=str(payload["kind"]),
            status=str(payload["status"]),
            latency_ms=float(payload.get("latency_ms", 0.0)),
            tokens_in=int(payload.get("tokens_in", 0)),
            tokens_out=int(payload.get("tokens_out", 0)),
            cost_usd=float(payload.get("cost_usd", 0.0)),
            error=None if payload.get("error") is None else str(payload["error"]),
        )


@dataclass(frozen=True)
class ItemResult:
    item_id: str
    passed: bool
    score: float
    latency_ms: float
    planner_overhead_ms: float
    cost_usd: float
    tokens_in: int
    tokens_out: int
    schema_violation: bool
    status: ItemStatus
    failure_class: str
    error: str | None = None
    spans: tuple[SpanRecord, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["spans"] = [span.as_dict() for span in self.spans]
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> ItemResult:
        return cls(
            item_id=str(payload["item_id"]),
            passed=bool(payload["passed"]),
            score=float(payload["score"]),
            latency_ms=float(payload["latency_ms"]),
            planner_overhead_ms=float(payload["planner_overhead_ms"]),
            cost_usd=float(payload["cost_usd"]),
            tokens_in=int(payload["tokens_in"]),
            tokens_out=int(payload["tokens_out"]),
            schema_violation=bool(payload["schema_violation"]),
            status="harness_error" if payload["status"] == "harness_error" else "ok",
            failure_class=str(payload["failure_class"]),
            error=None if payload.get("error") is None else str(payload["error"]),
            spans=tuple(SpanRecord.from_dict(span) for span in payload.get("spans", []) or []),
        )


__all__ = ["FAILURE_CLASSES", "ItemResult", "ItemStatus", "SpanRecord"]
