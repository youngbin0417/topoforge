"""Provider contract: deterministic fixture, replay fidelity, OpenAI-compatible adapter."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from topoforge.runtime.openai_compat import OpenAICompatProvider
from topoforge.runtime.provider import (
    ChatRequest,
    ChatResponse,
    FixtureNotFound,
    FixtureProvider,
    Provider,
    ProviderError,
    ReplayProvider,
    provider_from_mode,
    request_digest,
    synthesize,
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "doc_type": {"enum": ["invoice", "contract"], "type": "string"},
        "total": {"type": "number"},
        "lines": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["doc_type", "total"],
    "additionalProperties": False,
}


def _request(schema: dict[str, Any] | None = SCHEMA, *, item_id: str | None = None) -> ChatRequest:
    return ChatRequest(
        model="gpt-4.1-mini",
        system="sys",
        user="user text",
        response_schema=schema,
        item_id=item_id,
    )


async def test_fixture_provider_is_deterministic_and_schema_shaped() -> None:
    provider = FixtureProvider()
    first = await provider.chat(_request())
    second = await provider.chat(_request())
    assert first.data == second.data
    assert isinstance(first.data, dict)
    assert set(first.data) >= {"doc_type", "total"}
    assert first.data["doc_type"] in {"invoice", "contract"}
    assert first.provider_mode == "fixture"
    assert first.cost_usd == 0.0


async def test_fixture_provider_returns_text_when_no_schema() -> None:
    response = await FixtureProvider().chat(_request(schema=None))
    assert response.data is None
    assert response.text == "fixture-answer"


def test_request_digest_changes_with_prompt_and_schema() -> None:
    base = request_digest(_request())
    other_prompt = request_digest(
        ChatRequest(model="gpt-4.1-mini", system="sys", user="other", response_schema=SCHEMA)
    )
    other_schema = request_digest(
        ChatRequest(model="gpt-4.1-mini", system="sys", user="other", response_schema=None)
    )
    assert len(base) == 16
    assert base != other_prompt != other_schema


def test_synthesize_covers_emitted_schema_subset() -> None:
    assert synthesize(None, 1) is None
    assert synthesize({"type": "boolean"}, 1) is True
    assert synthesize({"type": "null"}, 1) is None
    assert isinstance(synthesize({"type": "integer"}, 3), int)
    assert isinstance(synthesize({"type": "number"}, 3), float)
    assert synthesize({"enum": ["a", "b"]}, 1) == "b"
    entries = synthesize({"type": "array", "items": {"type": "integer"}}, 3)
    assert isinstance(entries, list) and all(isinstance(item, int) for item in entries)
    mapped = synthesize({"type": "object", "additionalProperties": {"type": "string"}}, 1)
    assert isinstance(mapped, dict) and isinstance(mapped["key"], str)
    union = synthesize({"anyOf": [{"type": "string"}, {"type": "integer"}]}, 0)
    assert union is not None


async def test_replay_provider_plays_recorded_response(tmp_path: Path) -> None:
    payload = {
        "text": '{"doc_type": "invoice", "total": 10.0}',
        "model": "gpt-4.1-mini",
        "tokens_in": 11,
        "tokens_out": 7,
        "cost_usd": 0.0001,
        "latency_ms": 1234.0,
    }
    (tmp_path / "item-1.json").write_text(json.dumps(payload), encoding="utf-8")
    provider = ReplayProvider(tmp_path)
    response = await provider.chat(_request(item_id="item-1"))
    assert response.data == {"doc_type": "invoice", "total": 10.0}
    assert response.tokens_in == 11
    assert response.provider_mode == "replay"
    assert response.latency_ms == 1234.0
    assert await provider.health() is True


async def test_replay_provider_missing_fixture_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FixtureNotFound):
        await ReplayProvider(tmp_path).chat(_request(item_id="missing"))


async def test_replay_provider_reads_by_digest_when_item_id_absent(tmp_path: Path) -> None:
    key = request_digest(_request())
    (tmp_path / f"{key}.json").write_text(json.dumps({"text": "recorded"}), encoding="utf-8")
    response = await ReplayProvider(tmp_path).chat(_request())
    assert response.text == "recorded"
    assert response.data is None


def test_provider_from_mode_validates_configuration() -> None:
    assert isinstance(provider_from_mode("fixture"), Provider)
    with pytest.raises(ProviderError):
        provider_from_mode("replay")
    with pytest.raises(ProviderError):
        provider_from_mode("nope")
    with pytest.raises(ProviderError):
        provider_from_mode("real")


class _FakeUsage:
    prompt_tokens = 100
    completion_tokens = 20


class _FakeMessage:
    content = '{"doc_type": "invoice", "total": 12.5}'


class _FakeChoice:
    message = _FakeMessage()
    finish_reason = "stop"


class _FakeCompletion:
    model = "gpt-4.1-mini"
    usage = _FakeUsage()
    choices: tuple[_FakeChoice, ...] = (_FakeChoice(),)


class _FakeCompletions:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.calls = calls

    async def create(self, **kwargs: Any) -> _FakeCompletion:
        self.calls.append(kwargs)
        return _FakeCompletion()


class _FakeChat:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.completions = _FakeCompletions(calls)


class _FakeClient:
    def __init__(self, calls: list[dict[str, Any]]) -> None:
        self.chat = _FakeChat(calls)

    async def close(self) -> None:
        return None


def test_openai_compat_requires_key() -> None:
    with pytest.raises(ProviderError):
        OpenAICompatProvider(api_key=None)


async def test_openai_compat_prices_tokens_and_parses_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAICompatProvider(api_key="test-key-not-real", base_url="https://example.test/v1")
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(provider, "_client", _FakeClient(calls))
    response = await provider.chat(_request())
    assert response.provider_mode == "real"
    assert response.data == {"doc_type": "invoice", "total": 12.5}
    assert response.tokens_in == 100
    assert response.tokens_out == 20
    assert response.cost_usd == pytest.approx((100 * 0.40 + 20 * 1.60) / 1_000_000)
    assert calls[0]["response_format"]["type"] == "json_schema"
    assert calls[0]["max_tokens"] == 1024
    await provider.aclose()


async def test_openai_compat_health_is_a_boolean_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAICompatProvider(api_key="test-key-not-real", base_url="https://example.test/v1")

    class _Broken:
        @property
        def models(self) -> Any:
            raise RuntimeError("unreachable")

    monkeypatch.setattr(provider, "_client", _Broken())
    assert await provider.health() is False


async def test_openai_compat_negotiates_structured_output_downwards() -> None:
    provider = OpenAICompatProvider(api_key="test-key-not-real", base_url="https://example.test/v1")
    assert provider.structured_mode == "auto"
    assert provider.should_fallback("response_format json_schema is not supported")
    provider.apply_fallback()
    assert provider.structured_mode == "json_object"
    assert provider.should_fallback("Unsupported parameter: 'response_format'")
    provider.apply_fallback()
    assert provider.structured_mode == "none"
    assert not provider.should_fallback("response_format json_schema is not supported")
    await provider.aclose()


async def test_openai_compat_prices_a_gateway_model_at_the_requested_rate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """vLLM/Ollama answer with their own model id; a custom TF_BASE_URL must still cost out."""

    class _GatewayCompletion(_FakeCompletion):
        model = "Qwen2.5-7B-Instruct"

    class _GatewayCompletions(_FakeCompletions):
        async def create(self, **kwargs: Any) -> Any:
            self.calls.append(kwargs)
            return _GatewayCompletion()

    class _GatewayChat(_FakeChat):
        def __init__(self, calls: list[dict[str, Any]]) -> None:
            self.completions = _GatewayCompletions(calls)

    class _GatewayClient(_FakeClient):
        def __init__(self, calls: list[dict[str, Any]]) -> None:
            self.chat = _GatewayChat(calls)

    provider = OpenAICompatProvider(api_key="test-key-not-real", base_url="https://example.test/v1")
    monkeypatch.setattr(provider, "_client", _GatewayClient([]))

    response = await provider.chat(_request())
    assert response.model == "Qwen2.5-7B-Instruct"
    assert response.cost_usd == pytest.approx((100 * 0.40 + 20 * 1.60) / 1_000_000)
    await provider.aclose()


def test_chat_response_is_frozen() -> None:
    response = ChatResponse(text="x")
    with pytest.raises(dataclasses.FrozenInstanceError):
        response.text = "y"  # type: ignore[misc]  # reason: proving immutability
