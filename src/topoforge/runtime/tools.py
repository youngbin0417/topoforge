"""Tool registry for ``tool`` nodes.

A genome only names a tool (``ToolRef``); the implementation lives here. Emitted services
carry this module plus their own registry construction, so a delivered service never reaches
back into the engine.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

ToolFunc = Callable[[Any], Awaitable[Any]]


class ToolRegistry:
    def __init__(self, tools: Mapping[str, ToolFunc] | None = None) -> None:
        self._tools: dict[str, ToolFunc] = dict(tools or {})

    def register(self, name: str, func: ToolFunc) -> None:
        self._tools[name] = func

    def get(self, name: str) -> ToolFunc | None:
        return self._tools.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))


def wrap_sync(func: Callable[[Any], Any]) -> ToolFunc:
    """Adapt a pure sync tool to the async registry without blocking the loop."""

    async def _call(arg: Any) -> Any:
        return func(arg)

    return _call


async def _word_count(arg: Any) -> dict[str, int]:
    text = arg if isinstance(arg, str) else str(arg)
    words = [part for part in re.split(r"\s+", text.strip()) if part]
    return {"words": len(words), "characters": len(text)}


async def _echo(arg: Any) -> Any:
    return arg


BUILTIN_TOOL_NAMES: tuple[str, ...] = ("echo", "word_count")


def builtin_tools() -> ToolRegistry:
    """Tools every emitted service can carry without external code."""
    return ToolRegistry({"echo": _echo, "word_count": _word_count})


async def call_with_retry(
    func: ToolFunc,
    arg: Any,
    *,
    max_attempts: int,
    backoff_ms: int,
    jitter: bool,
    deadline_ms: float,
) -> tuple[Any, int, BaseException | None]:
    """Run a tool with retries. Returns ``(result, attempts, last_error)``."""
    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            result = await asyncio.wait_for(func(arg), timeout=max(deadline_ms / 1000.0, 0.001))
            return result, attempt, None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_error = exc
            if attempt < max_attempts and backoff_ms > 0:
                delay = backoff_ms * (2 ** (attempt - 1))
                if jitter:
                    delay = delay * (0.5 + (attempt % 2) * 0.25)
                await asyncio.sleep(delay / 1000.0)
    return None, max_attempts, last_error


__all__ = [
    "BUILTIN_TOOL_NAMES",
    "ToolFunc",
    "ToolRegistry",
    "builtin_tools",
    "call_with_retry",
    "wrap_sync",
]
