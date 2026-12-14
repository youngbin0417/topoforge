"""Domain exceptions for the engine itself (AGENTS §5.3).

Runtime failures that a delivered service can hit live in ``topoforge.runtime.deadline`` so the
emitted code carries no engine dependency; these are the engine's own "we broke it" cases.
"""

from __future__ import annotations


class TopoForgeError(Exception):
    """Base class for engine failures."""


class CompileError(TopoForgeError):
    """A genome could not be compiled: IR diagnostics carried an error."""

    def __init__(self, message: str, *, errors: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.errors = errors


class EmitError(TopoForgeError):
    """Emission could not produce a service, or the emit gate failed."""


class EvalError(TopoForgeError):
    """Evaluation failed before it produced metrics."""


__all__ = ["CompileError", "EmitError", "EvalError", "TopoForgeError"]
