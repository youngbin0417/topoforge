"""A deterministic stand-in model for structure tests of the evolution loop.

It reads the document the workflow passes in, looks that text up in an oracle built from the
dataset, and returns the gold object — or one deterministic corruption of it. How often it is
right depends on the model tier and the temperature, which is the shape a real provider's error
profile has on this benchmark: a stronger tier is right more often, a hotter sample disagrees
more, and a vote over several samples can repair what a single sample gets wrong.

That gives ASHA and evolution tests a *ranking* to assert instead of only checking that code
runs. It is a test double and nothing more: ``mode`` is ``"fixture"``, so every metric it
produces is fixture-labelled and can never be reported as accuracy (AGENTS §6.1).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from topoforge.benchmarks.common.protocol import Item
from topoforge.eval.dataset import render_item_text
from topoforge.runtime.provider import ChatRequest, ChatResponse

QUALITY: dict[str, float] = {
    "gpt-4.1-nano": 0.25,
    "gpt-4.1-mini": 0.55,
    "gpt-4.1": 0.78,
    "o4-mini": 0.93,
}
COST_USD: dict[str, float] = {
    "gpt-4.1-nano": 0.0002,
    "gpt-4.1-mini": 0.0009,
    "gpt-4.1": 0.0038,
    "o4-mini": 0.0140,
}
LATENCY_MS: dict[str, int] = {
    "gpt-4.1-nano": 900,
    "gpt-4.1-mini": 2_600,
    "gpt-4.1": 7_400,
    "o4-mini": 12_500,
}


def _unit(*parts: str) -> float:
    digest = hashlib.sha256("|".join(parts).encode()).digest()
    return int.from_bytes(digest[:6], "big") / float(1 << 48)


def _corrupt(gold: Mapping[str, Any], token: float) -> dict[str, Any]:
    """Four ways to be wrong that the Track A scorer can see."""
    damaged = copy.deepcopy(dict(gold))
    mode = int(token * 4) % 4
    amounts = damaged.get("amounts")
    if mode == 0 and isinstance(amounts, list) and amounts:
        amounts[0]["value"] = float(amounts[0]["value"]) * 0.01  # unit misread
    elif mode == 1:
        damaged["doc_type"] = "guarantee" if gold.get("doc_type") != "guarantee" else "covenant"
    elif mode == 2:
        borrower = damaged.get("borrower")
        if isinstance(borrower, dict):
            borrower["name"] = "잘못된 상호"
    else:
        damaged.pop("risk_flags", None)
    return damaged


class ScriptedProvider:
    """Tier- and temperature-aware deterministic answers drawn from the dataset's own labels."""

    name = "scripted"
    mode = "fixture"

    def __init__(self, items: Sequence[Item], *, sleep: bool = False) -> None:
        self._oracle = {render_item_text(item).strip(): item.gold for item in items}
        self._sleep = sleep
        self.calls = 0

    def _lookup(self, text: str) -> Mapping[str, Any] | None:
        key = text.strip()
        found = self._oracle.get(key)
        if found is not None:
            return found
        head = key[:120]
        for candidate, gold in self._oracle.items():
            if candidate.startswith(head):
                return gold
        return None

    async def chat(self, req: ChatRequest) -> ChatResponse:
        self.calls += 1
        model = req.model
        temperature = req.temperature
        quality = QUALITY.get(model, 0.5)
        quality = max(0.05, quality - 0.35 * temperature)
        draw = _unit(req.user, model, f"{temperature:.2f}")
        gold = self._lookup(req.user)
        if gold is not None:
            data: Any = (
                copy.deepcopy(dict(gold))
                if draw < quality
                else _corrupt(gold, _unit(req.user, model, "corrupt", f"{temperature:.2f}"))
            )
        else:
            data = {"error": "no document"}
        text = json.dumps(data, ensure_ascii=False, sort_keys=True)
        latency = LATENCY_MS.get(model, 1_000)
        if self._sleep:
            await asyncio.sleep(latency / 1000.0)
        return ChatResponse(
            text=text,
            data=data,
            model=model,
            tokens_in=max(1, len(req.user) // 4),
            tokens_out=max(1, len(text) // 4),
            cost_usd=COST_USD.get(model, 0.001),
            provider_mode="fixture",
            latency_ms=float(latency),
            structured_mode="json_object" if req.response_schema else "none",
        )

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class AlwaysWrongProvider(ScriptedProvider):
    """Never reproduces the gold object; used to prove a broken genome scores zero, not 'meh'."""

    async def chat(self, req: ChatRequest) -> ChatResponse:
        response = await super().chat(req)
        data = {"doc_type": "covenant", "borrower": {}, "amounts": [], "risk_flags": []}
        return ChatResponse(
            text=json.dumps(data),
            data=data,
            model=response.model,
            tokens_in=response.tokens_in,
            tokens_out=response.tokens_out,
            cost_usd=response.cost_usd,
            provider_mode="fixture",
            latency_ms=response.latency_ms,
        )


__all__ = ["COST_USD", "QUALITY", "AlwaysWrongProvider", "ScriptedProvider"]
