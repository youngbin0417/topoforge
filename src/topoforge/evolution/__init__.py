"""Evolution: the loop that turns seeds into a Pareto front of services.

It owns the only place where mutation, evaluation and the archive meet; each of those layers
stays ignorant of the others.
"""

from __future__ import annotations

from .artifacts import GenerationRecord, render_report, write_run
from .engine import EvolutionResult, default_provider, evolve, run_evolve

__all__ = [
    "EvolutionResult",
    "GenerationRecord",
    "default_provider",
    "evolve",
    "render_report",
    "run_evolve",
    "write_run",
]
