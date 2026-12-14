"""Model provider interface plus the deterministic providers used for structural tests.

``Provider`` is the only door to a model. ``FixtureProvider`` answers without a network and
is for structure only (SPEC §8.4): its pass_rate is never a performance claim.
``ReplayProvider`` plays back recorded responses and never replays latency.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ChatRequest:
    model: str
    system: str
    user: str
    temperature: float = 0.0
    max_output_tokens: int = 1024
    response_schema: dict[str, Any] | None = None
    response_schema_name: str = "output"
    item_id: str | None = None
    metadata: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ChatResponse:
    text: str
    data: Any = None
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    finish_reason: str = "stop"
    provider_mode: str = "fixture"
    latency_ms: float = 0.0
    structured_mode: str = "none"  # json_schema | json_object | none
    cached: bool = False


@runtime_checkable
class Provider(Protocol):
    name: str
    mode: str

    async def chat(self, req: ChatRequest) -> ChatResponse: ...

    async def health(self) -> bool: ...

    async def aclose(self) -> None: ...


class ProviderError(RuntimeError):
    """The provider could not produce an answer."""


class FixtureNotFound(ProviderError):
    """A replay fixture is missing. Falling back to synthetic would fake a regression test."""


def request_digest(req: ChatRequest) -> str:
    payload = json.dumps(
        {
            "model": req.model,
            "system": req.system,
            "user": req.user,
            "temperature": req.temperature,
            "schema": req.response_schema,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _estimate_tokens(text: str) -> int:
    # Deterministic and provider-agnostic: a structural stand-in, never a cost claim.
    return max(1, len(text) // 4)


def _seed_for(req: ChatRequest) -> int:
    return int(request_digest(req), 16)


def synthesize(schema: Mapping[str, Any] | None, seed: int) -> Any:
    """Build a deterministic value that satisfies the emitted JSON Schema subset."""
    if not schema:
        return None
    if "anyOf" in schema:
        variants = schema["anyOf"]
        return synthesize(variants[seed % len(variants)] if variants else None, seed // 7 + 1)
    if "enum" in schema:
        values = schema["enum"]
        return values[seed % len(values)] if values else None
    declared = schema.get("type")
    if declared == "object":
        properties = schema.get("properties", {})
        result: dict[str, Any] = {}
        for index, (key, sub) in enumerate(sorted(properties.items())):
            result[key] = synthesize(sub, seed + index * 31 + 1)
        extra = schema.get("additionalProperties")
        if isinstance(extra, Mapping) and not result:
            result["key"] = synthesize(extra, seed + 7)
        return result
    if declared == "array":
        items = schema.get("items")
        count = 1 + seed % 2
        return [synthesize(items, seed + index + 1) for index in range(count)]
    if declared == "integer":
        return seed % 100
    if declared == "number":
        return float(seed % 100)
    if declared == "boolean":
        return bool(seed % 2)
    if declared == "null":
        return None
    if declared == "string":
        alphabet = "abcdefghijklmnopqrstuvwxyz"
        suffix = "".join(alphabet[(seed >> (index * 5)) % 26] for index in range(4))
        return f"fixture-{suffix}"
    return None


class FixtureProvider:
    """Deterministic synthetic answers (structure tests only).

    ``latency_ms`` adds a fixed, artificial delay so timeout and deadline paths can be
    exercised deterministically. It is a test knob, never a latency measurement.
    """

    def __init__(self, *, mode: str = "fixture", latency_ms: int = 0) -> None:
        self.name = "fixture"
        self.mode = mode
        self._latency_ms = latency_ms

    async def chat(self, req: ChatRequest) -> ChatResponse:
        started = time.perf_counter()
        data = synthesize(req.response_schema, _seed_for(req))
        text = json.dumps(data, ensure_ascii=False) if data is not None else "fixture-answer"
        if self._latency_ms:
            await asyncio.sleep(self._latency_ms / 1000.0)
        else:
            await asyncio.sleep(0)
        latency = (time.perf_counter() - started) * 1000.0
        return ChatResponse(
            text=text,
            data=data,
            model=req.model,
            tokens_in=_estimate_tokens(req.system + req.user),
            tokens_out=_estimate_tokens(text),
            cost_usd=0.0,
            provider_mode="fixture",
            latency_ms=latency,
            structured_mode="json_object" if req.response_schema else "none",
        )

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class ReplayProvider:
    """Plays recorded responses from ``<dir>/<item_id|digest>.json``."""

    def __init__(self, replay_dir: str | Path, *, mode: str = "replay") -> None:
        self.name = "replay"
        self.mode = mode
        self._dir = Path(replay_dir)

    def _path_for(self, req: ChatRequest) -> Path:
        key = req.item_id or request_digest(req)
        return self._dir / f"{key}.json"

    async def chat(self, req: ChatRequest) -> ChatResponse:
        path = self._path_for(req)
        if not path.is_file():
            raise FixtureNotFound(f"no replay fixture at {path.name}")
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        text = str(payload.get("text", ""))
        data = payload.get("data")
        if data is None and req.response_schema is not None:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
        return ChatResponse(
            text=text,
            data=data,
            model=str(payload.get("model", req.model)),
            tokens_in=int(payload.get("tokens_in", _estimate_tokens(req.system + req.user))),
            tokens_out=int(payload.get("tokens_out", _estimate_tokens(text))),
            cost_usd=float(payload.get("cost_usd", 0.0)),
            finish_reason=str(payload.get("finish_reason", "stop")),
            provider_mode="replay",
            latency_ms=float(payload.get("latency_ms", 0.0)),
            structured_mode="json_object" if req.response_schema else "none",
            cached=True,
        )

    async def health(self) -> bool:
        return self._dir.is_dir()

    async def aclose(self) -> None:
        return None


def provider_from_mode(
    mode: str,
    *,
    replay_dir: str | Path | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    timeout_ms: int = 30_000,
    max_retries: int = 2,
    fixture_latency_ms: int = 0,
) -> Provider:
    """Build the provider named by ``TF_PROVIDER_MODE``."""
    if mode == "fixture":
        return FixtureProvider(latency_ms=fixture_latency_ms)
    if mode == "replay":
        if replay_dir is None:
            raise ProviderError("replay mode needs a replay directory")
        return ReplayProvider(replay_dir)
    if mode == "real":
        from .openai_compat import OpenAICompatProvider

        return OpenAICompatProvider(
            base_url=base_url,
            api_key=api_key,
            timeout_ms=timeout_ms,
            max_retries=max_retries,
        )
    raise ProviderError(f"unknown provider mode '{mode}'")


__all__ = [
    "ChatRequest",
    "ChatResponse",
    "FixtureNotFound",
    "FixtureProvider",
    "Provider",
    "ProviderError",
    "ReplayProvider",
    "provider_from_mode",
    "request_digest",
    "synthesize",
]
