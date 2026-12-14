"""Framework-free runtime used by emitted services.

The modules here are copied verbatim into ``build/<track>/service/runtime/`` and must never
import ``topoforge``: :mod:`topoforge.runtime.ir_bridge` stays behind as the only bridge.
"""

from __future__ import annotations

from .executor import Executor, RunMetrics, RunResult
from .spec import EdgeSpec, GraphSpec, NodeSpec
from .trace import Span, TraceCollector

__all__ = [
    "EdgeSpec",
    "Executor",
    "GraphSpec",
    "NodeSpec",
    "RunMetrics",
    "RunResult",
    "Span",
    "TraceCollector",
]
