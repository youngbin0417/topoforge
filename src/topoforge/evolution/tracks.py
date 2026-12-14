"""Per-track wiring: benchmark object, SLA, tool registry, mutation-side tool types.

The engine, the bench command and the reflective operators all need to know which benchmark they
are working on without importing each other's tables. This module is the one place that maps a
track id to those pieces, so adding a track is one entry here plus its own package.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from ..benchmarks.common.protocol import BenchTrack
from ..benchmarks.track_a.scoring import TRACK_A, TRACK_A_SLA_VALUES
from ..benchmarks.track_b.runbooks import runbook_search_tool
from ..benchmarks.track_b.scoring import TRACK_B, TRACK_B_SLA_VALUES
from ..eval.metrics import SlaSpec
from ..ir.types import ANY, STRING, TopoType
from ..runtime.tools import ToolRegistry, builtin_tools


@dataclass(frozen=True)
class TrackSetup:
    """Everything the engine needs for one benchmark track."""

    track_id: str
    track: BenchTrack
    sla: SlaSpec
    # Tool names a genome may name, with the (input, output) types the IR validates against.
    tool_types: Mapping[str, tuple[TopoType, TopoType]] = field(default_factory=dict)
    # Real implementations the evaluator registers, so a ``tool`` node actually runs.
    tools: Mapping[str, object] = field(default_factory=dict)

    def registry(self) -> ToolRegistry:
        base = builtin_tools()
        for name, func in self.tools.items():
            base.register(name, func)  # type: ignore[arg-type]  # reason: ToolFunc at the edge
        return base


def _sla(values: dict[str, float]) -> SlaSpec:
    return SlaSpec(
        min_pass_rate=values["min_pass_rate"],
        max_p95_latency_ms=int(values["max_p95_latency_ms"]),
        max_cost_usd_per_run=values["max_cost_usd_per_run"],
        max_schema_violation_rate=values["max_schema_violation_rate"],
    )


def _track_a() -> TrackSetup:
    return TrackSetup(track_id="a", track=TRACK_A, sla=_sla(TRACK_A_SLA_VALUES))


def _track_b() -> TrackSetup:
    return TrackSetup(
        track_id="b",
        track=TRACK_B,
        sla=_sla(TRACK_B_SLA_VALUES),
        tool_types={"runbook_search": (STRING, ANY)},
        tools={"runbook_search": runbook_search_tool},
    )


_TRACKS = {"a": _track_a, "b": _track_b}


def track_ids() -> tuple[str, ...]:
    return tuple(sorted(_TRACKS))


def setup_for(track: str) -> TrackSetup:
    builder = _TRACKS.get(track)
    if builder is None:
        raise KeyError(f"unknown track '{track}' (have {list(track_ids())})")
    return builder()


def default_sla(track: str) -> SlaSpec:
    return setup_for(track).sla


__all__ = ["TrackSetup", "default_sla", "setup_for", "track_ids"]
