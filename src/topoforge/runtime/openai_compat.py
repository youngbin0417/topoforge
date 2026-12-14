"""The standard provider adapter: one class for OpenAI, vLLM, Ollama and in-house gateways.

D-1 (SPEC §2.4): the only thing that changes between endpoints is ``TF_BASE_URL`` and
``TF_API_KEY``. Structured output is negotiated: ``json_schema`` first, then ``json_object``
plus client-side validation, then plain text. The verifier node still owns the verdict.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from openai import AsyncOpenAI, BadRequestError, UnprocessableEntityError

from .cost import DEFAULT_PRICING, PricingError, cost_usd
from .provider import ChatRequest, ChatResponse, ProviderError

logger = logging.getLogger(__name__)

_NEGOTIATION_SIGNALS = ("response_format", "json_schema", "json_object")
_STRUCTURED_FALLBACK = {"json_schema": "json_object", "json_object": "none", "auto": "json_object"}


class OpenAICompatProvider:
    """``openai`` SDK behind the ``Provider`` protocol (D-1)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout_ms: int = 30_000,
        max_retries: int = 2,
        pricing: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        if not api_key:
            raise ProviderError("real provider needs TF_API_KEY")
        self.name = "openai_compat"
        self.mode = "real"
        self._pricing = DEFAULT_PRICING if pricing is None else pricing
        self._structured_mode = "auto"
        self._client = AsyncOpenAI(
            base_url=base_url or None,
            api_key=api_key,
            timeout=timeout_ms / 1000.0,
            max_retries=max_retries,
        )

    @property
    def structured_mode(self) -> str:
        return self._structured_mode

    def _cost(
        self, response_model: str, requested_model: str, tokens_in: int, tokens_out: int
    ) -> float:
        """Price the answer, falling back to the rate of the model the policy asked for.

        A gateway (vLLM, Ollama, an in-house proxy) answers with its own model id, which the
        default table does not carry; without this the first call would die on PricingError and
        every run against a custom TF_BASE_URL would return 500. Charging the requested model's
        rate keeps the run alive without pretending the answer was free.
        """
        try:
            return cost_usd(response_model, tokens_in, tokens_out, pricing=self._pricing)
        except PricingError:
            if response_model == requested_model:
                raise
            logger.warning(
                "no price for model %r; charging it at %r's rate", response_model, requested_model
            )
            return cost_usd(requested_model, tokens_in, tokens_out, pricing=self._pricing)

    def should_fallback(self, message: str) -> bool:
        """Did the endpoint reject the current response_format? Decided from its message."""
        if _STRUCTURED_FALLBACK.get(self._structured_mode) is None:
            return False
        lowered = message.lower()
        return any(signal in lowered for signal in _NEGOTIATION_SIGNALS)

    def apply_fallback(self) -> None:
        self._structured_mode = _STRUCTURED_FALLBACK[self._structured_mode]

    def _response_format(self, req: ChatRequest) -> dict[str, Any] | None:
        if req.response_schema is None or self._structured_mode == "none":
            return None
        if self._structured_mode == "json_schema":
            return {
                "type": "json_schema",
                "json_schema": {
                    "name": req.response_schema_name,
                    "schema": req.response_schema,
                    "strict": False,
                },
            }
        if self._structured_mode == "json_object":
            return {"type": "json_object"}
        return {
            "type": "json_schema",
            "json_schema": {
                "name": req.response_schema_name,
                "schema": req.response_schema,
                "strict": False,
            },
        }

    async def chat(self, req: ChatRequest) -> ChatResponse:
        started = time.perf_counter()
        messages = [
            {"role": "system", "content": req.system},
            {"role": "user", "content": req.user},
        ]
        while True:
            response_format = self._response_format(req)
            kwargs: dict[str, Any] = {
                "model": req.model,
                "messages": messages,
                "temperature": req.temperature,
                "max_tokens": req.max_output_tokens,
            }
            if response_format is not None:
                kwargs["response_format"] = response_format
            try:
                completion = await self._client.chat.completions.create(**kwargs)
                break
            except (BadRequestError, UnprocessableEntityError) as exc:
                if response_format is not None and self.should_fallback(str(exc)):
                    self.apply_fallback()
                    continue
                raise ProviderError(
                    f"provider rejected the request (status {getattr(exc, 'status_code', '?')})"
                ) from None

        content = completion.choices[0].message.content or ""
        usage = completion.usage
        tokens_in = int(getattr(usage, "prompt_tokens", 0) or 0)
        tokens_out = int(getattr(usage, "completion_tokens", 0) or 0)
        data: Any = None
        if req.response_schema is not None:
            try:
                data = json.loads(content)
            except json.JSONDecodeError:
                data = None
        response_model = completion.model or req.model
        cost = self._cost(response_model, req.model, tokens_in, tokens_out)
        return ChatResponse(
            text=content,
            data=data,
            model=response_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost,
            finish_reason=str(completion.choices[0].finish_reason or "stop"),
            provider_mode="real",
            latency_ms=(time.perf_counter() - started) * 1000.0,
            structured_mode=self._structured_mode,
        )

    async def health(self) -> bool:
        try:
            await self._client.models.list()
        except Exception:
            # Health is a boolean probe; the caller decides what to do with an unreachable host.
            return False
        return True

    async def aclose(self) -> None:
        await self._client.close()


__all__ = ["OpenAICompatProvider"]
