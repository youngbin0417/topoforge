"""Per-run tracing with content-free spans.

Prompts and documents never enter a span: only node ids, status, timing, token/cost counts,
and a digest of the output. That rule is what lets traces be logged in a public repository.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Span:
    node: str
    kind: str
    status: str  # ok | error | timeout | skipped
    latency_ms: float
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    output_digest: str | None = None
    error: str | None = None
    loop_iteration: int = 0
    provider_mode: str = "none"


@dataclass
class TraceCollector:
    """Keeps spans in execution order and serializes them in one place."""

    spans: list[Span] = field(default_factory=list)

    def record(self, span: Span) -> None:
        self.spans.append(span)

    def as_dicts(self) -> list[dict[str, Any]]:
        return [asdict(span) for span in self.spans]

    def summary(self) -> dict[str, Any]:
        tokens_in = sum(span.tokens_in for span in self.spans)
        tokens_out = sum(span.tokens_out for span in self.spans)
        cost = sum(span.cost_usd for span in self.spans)
        return {
            "node_count": len(self.spans),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": cost,
        }

    def write_jsonl(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(asdict(span), ensure_ascii=False, sort_keys=True) for span in self.spans
        ]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def digest(value: Any) -> str:
    """A stable fingerprint of a value, so traces avoid carrying the value itself."""
    blob = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()


__all__ = ["Span", "TraceCollector", "digest"]
