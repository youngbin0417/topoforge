"""The evidence reflective mutation reads (SPEC §5.4).

A ``FailureTrace`` is one failed item's content-free record: the failure class a deterministic
rule assigned, the node spans of the run, and the assertion codes. It carries no prompt, no
document and no customer text — the same rule the runtime trace follows, so a trace can be
logged, cached and committed in a public artifact.

``ReflectionEvidence`` is the per-generation digest of those traces that the operators receive
through ``MutationContext``. Keeping the model here (and not in ``eval``) lets ``mutator`` stay
free of the evaluation package: the engine is the only place that converts one into the other.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# The eight deterministic classes of SPEC §5.4, in the order the SPEC lists them.
FAILURE_CLASSES: tuple[str, ...] = (
    "schema_invalid",
    "missing_field",
    "hallucinated_value",
    "unit_scale",
    "wrong_enum",
    "reasoning_depth",
    "context_insufficient",
    "disagreement",
)

# Classes no structural change can address; a trace of this kind is evidence, not a target.
UNREFLECTABLE: frozenset[str] = frozenset({"harness_error", "unclassified", "reasoning_depth"})


@dataclass(frozen=True)
class TraceSpan:
    """One node's slice of a failed run."""

    node: str
    kind: str
    status: str = "ok"
    latency_ms: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    error: str | None = None

    @property
    def failed(self) -> bool:
        return self.status not in ("ok", "skipped")


@dataclass(frozen=True)
class FailureTrace:
    """One failed item: what is wrong, where it happened, and how the run spent its time."""

    item_id: str
    failure_class: str
    genome_id: str = ""
    spans: tuple[TraceSpan, ...] = ()
    assertion_codes: tuple[str, ...] = ()

    def slowest_node(self) -> TraceSpan | None:
        candidates = [span for span in self.spans if span.kind in ("llm", "tool")]
        return max(candidates, key=lambda span: span.latency_ms) if candidates else None


@dataclass(frozen=True)
class ReflectionEvidence:
    """Failed items grouped by class — the only input an R operator is allowed to act on."""

    by_class: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    genome_id: str = ""

    @classmethod
    def from_traces(cls, traces: Iterable[FailureTrace]) -> ReflectionEvidence:
        grouped: dict[str, list[str]] = {}
        genome_id = ""
        for trace in traces:
            grouped.setdefault(trace.failure_class, []).append(trace.item_id)
            genome_id = genome_id or trace.genome_id
        return cls(
            by_class={name: tuple(sorted(ids)) for name, ids in sorted(grouped.items())},
            genome_id=genome_id,
        )

    def count(self, *classes: str) -> int:
        return sum(len(self.by_class.get(name, ())) for name in classes)

    def items(self, *classes: str) -> tuple[str, ...]:
        return tuple(sorted({item for name in classes for item in self.by_class.get(name, ())}))

    def classes(self) -> tuple[str, ...]:
        return tuple(sorted(self.by_class))

    def is_empty(self) -> bool:
        return self.count(*self.classes()) == 0

    def actionable(self) -> tuple[str, ...]:
        return tuple(name for name in self.classes() if name not in UNREFLECTABLE)

    def as_dict(self) -> dict[str, object]:
        return {
            "genome_id": self.genome_id,
            "counts": {name: len(ids) for name, ids in self.by_class.items()},
        }


__all__ = [
    "FAILURE_CLASSES",
    "UNREFLECTABLE",
    "FailureTrace",
    "ReflectionEvidence",
    "TraceSpan",
]
