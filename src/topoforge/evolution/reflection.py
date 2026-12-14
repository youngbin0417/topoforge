"""Real-mode reflection: ask the provider for the correction sentence (SPEC §5.4).

Under ``fixture`` a reflective operator adds one audited sentence (``PromptPatch.CORRECTIONS``).
Under ``real`` the engine first asks the provider what to add, given the failure class, how many
items carried it, and the prompt that produced them — and then hands the answer to the same
operator, which still enforces the length cap, the growth budget and the patch count. A model
answer that breaks those rules is dropped; the operator falls back to the fixed sentence, so a
bad hint can never make a prompt worse than no hint at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..ir import TopologyGenome
from ..mutator import ReflectionEvidence
from ..mutator.reflective import PromptPatch, scored_llm
from ..runtime.provider import ChatRequest, Provider

MAX_HINT_CHARS = 220
REFLECTION_SYSTEM = (
    "You improve the system prompt of one extraction step in an agent workflow. "
    "You are given a failure class, the number of items that failed with it, and the prompt. "
    'Reply with one JSON object: {"correction": "<one sentence to append>", "reason": "<why>"}. '
    "The sentence must be short (under 200 characters), general (no item ids, no document text), "
    "and must tell the model what to do differently."
)
REFLECTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "correction": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["correction"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ReflectionHint:
    """One accepted model-proposed correction, with what it cost."""

    failure_class: str
    correction: str
    items: int
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    model: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "failure_class": self.failure_class,
            "correction": self.correction,
            "items": self.items,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
            "model": self.model,
        }


def _usable(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    single_line = " ".join(text.split())
    if not single_line or len(single_line) > MAX_HINT_CHARS:
        return None
    return single_line


async def propose_hints(
    provider: Provider,
    evidence: ReflectionEvidence,
    genome: TopologyGenome,
    *,
    limit: int = 2,
) -> tuple[dict[str, str], tuple[ReflectionHint, ...]]:
    """Ask the provider for corrections for the actionable failure classes.

    Returns ``(hints, accepted)`` where ``hints`` is keyed by failure class and ready for
    ``MutationContext.reflection_hints``. Rejected answers are simply absent.
    """
    node = scored_llm(genome.graph)
    if node is None:
        return {}, ()
    model = genome.model_policy.tiers["small"]
    hints: dict[str, str] = {}
    accepted: list[ReflectionHint] = []
    for failure_class in evidence.actionable()[:limit]:
        items = evidence.count(failure_class)
        user = (
            f"failure_class: {failure_class}\nitems_failed: {items}\nprompt:\n{node.system_prompt}"
        )
        response = await provider.chat(
            ChatRequest(
                model=model,
                system=REFLECTION_SYSTEM,
                user=user,
                temperature=0.0,
                max_output_tokens=300,
                response_schema=REFLECTION_SCHEMA,
                response_schema_name="reflection",
            )
        )
        data = response.data if isinstance(response.data, dict) else {}
        correction = _usable(data.get("correction"))
        if correction is None:
            continue
        if correction in node.system_prompt:
            continue
        hints[failure_class] = correction
        accepted.append(
            ReflectionHint(
                failure_class=failure_class,
                correction=correction,
                items=items,
                tokens_in=response.tokens_in,
                tokens_out=response.tokens_out,
                cost_usd=response.cost_usd,
                model=response.model,
            )
        )
    return hints, tuple(accepted)


def fallback_sentence(failure_class: str) -> str | None:
    """The audited sentence a class gets when no usable hint exists."""
    return PromptPatch.CORRECTIONS.get(failure_class)


__all__ = [
    "MAX_HINT_CHARS",
    "REFLECTION_SCHEMA",
    "REFLECTION_SYSTEM",
    "ReflectionHint",
    "propose_hints",
]
