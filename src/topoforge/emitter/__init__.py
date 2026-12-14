"""JIT emitter: genome → standalone service tree, plus the emit gate."""

from __future__ import annotations

from .emitter import EmissionResult, emit
from .gate import CheckResult, GateReport, run_gate

__all__ = ["CheckResult", "EmissionResult", "GateReport", "emit", "run_gate"]
