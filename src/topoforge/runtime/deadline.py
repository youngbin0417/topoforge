"""Deadlines and the exceptions a run can end with.

The clock is injectable so tests can prove timeouts without sleeping.
"""

from __future__ import annotations

import time
from collections.abc import Callable


class RuntimeErrorBase(Exception):
    """Base class for failures inside the executor (emitted services carry this module)."""


class DeadlineExceeded(RuntimeErrorBase):
    """The run, or one node, ran out of time. Maps to HTTP 504."""


class CycleGuardError(RuntimeErrorBase):
    """A loop tried to iterate more times than ``max_loop_iterations``."""


class NodeExecutionError(RuntimeErrorBase):
    """A node could not run (missing handler, deadlock, unproduced output)."""


class SchemaViolationError(RuntimeErrorBase):
    """A value did not satisfy a declared schema. Maps to HTTP 502."""


class BudgetExceeded(RuntimeErrorBase):
    """The run spent more than its cost budget."""


class Deadline:
    """A monotonic budget shared by every node of one run."""

    def __init__(self, timeout_ms: float, *, clock: Callable[[], float] = time.perf_counter):
        self._clock = clock
        self._timeout_ms = float(timeout_ms)
        self._started = clock()

    @property
    def timeout_ms(self) -> float:
        return self._timeout_ms

    def elapsed_ms(self) -> float:
        return (self._clock() - self._started) * 1000.0

    def remaining_ms(self) -> float:
        return max(0.0, self._timeout_ms - self.elapsed_ms())

    def expired(self) -> bool:
        return self.remaining_ms() <= 0.0

    def budget_ms(self, requested_ms: float) -> float:
        """Clamp a node timeout to what is left of the run."""
        return max(1.0, min(float(requested_ms), self.remaining_ms()))


__all__ = [
    "BudgetExceeded",
    "CycleGuardError",
    "Deadline",
    "DeadlineExceeded",
    "NodeExecutionError",
    "RuntimeErrorBase",
    "SchemaViolationError",
]
