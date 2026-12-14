"""A deterministic incident-triage stand-in for structure experiments (T0 only).

It is **not** a model and never a measurement. It reads the evidence in the request the way a
careful operator would (the impact line gives severity, the deciding log line gives the cause, the
retrieved runbook list gives the id) and then adds a *modelled* defect rate that depends on the
tier and on what the prompt asks for. That is what makes it useful for one narrow question:
does reflective mutation change the shape of the answers in the direction its evidence claims?

Rules it models, one per R operator:

* a prompt that tells the model to copy enum values ("allowed values only") removes wrong-enum
  answers (R-1);
* a schema whose fields carry descriptions removes missing-field answers (R-2);
* a repair verifier removes schema-invalid answers on the retry (R-3);
* a ``retrieved`` input carrying runbook matches is the only way to answer ``runbook_id``
  correctly, so a genome without retrieval cannot pass (R-4).

``cost_usd`` and ``latency_ms`` are modelled constants, not measurements: a report built on this
provider carries ``provider_mode=simulated`` and cannot be quoted as accuracy, cost or latency
(AGENTS §6.1, SPEC §8.4).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ..benchmarks.track_b.dataset import _CAUSE_LINES, SEVERITY_BY_IMPACT
from ..benchmarks.track_b.schema import CAUSE_CODES, SERVICES
from ..runtime.provider import ChatRequest, ChatResponse

DEFECT_RATE: dict[str, float] = {"nano": 0.62, "small": 0.34, "medium": 0.16, "large": 0.05}
COST_USD: dict[str, float] = {
    "gpt-4.1-nano": 0.00012,
    "gpt-4.1-mini": 0.00038,
    "gpt-4.1": 0.0016,
    "o4-mini": 0.0041,
}
LATENCY_MS: dict[str, int] = {
    "gpt-4.1-nano": 240,
    "gpt-4.1-mini": 640,
    "gpt-4.1": 1_450,
    "o4-mini": 2_600,
}
ENUM_HINT = "allowed values only"
REQUIRED_HINT = "Return every required field"
_RUNBOOK = re.compile(r"rb-\d{4}-\d{2}")
_IMPACT = re.compile(r"impact: ?([^\"\n\\]+)")
_SERVICE = re.compile(r"service=([a-z0-9-]+)")

_PROMPT_MARKERS: dict[str, str] = {
    "enum": ENUM_HINT,
    "required": REQUIRED_HINT,
}


def _unit(*parts: str) -> float:
    digest = hashlib.sha256("|".join(parts).encode()).digest()
    return int.from_bytes(digest[:6], "big") / float(1 << 48)


def _evidence(text: str) -> tuple[str, str | None, str | None]:
    """Read service, severity and cause out of the prompt the workflow built."""
    service_match = _SERVICE.search(text)
    service = (
        service_match.group(1)
        if service_match
        else next((name for name in SERVICES if name in text), "")
    )
    impact_match = _IMPACT.search(text)
    severity = SEVERITY_BY_IMPACT.get(impact_match.group(1).strip()) if impact_match else None
    cause: str | None = None
    for name, lines in _CAUSE_LINES.items():
        if any(line[:40] in text for line in lines):
            cause = name
            break
    return service, severity, cause


def _wrong_cause(cause: str, token: float) -> str:
    for candidate in CAUSE_CODES:
        if candidate == cause:
            continue
        if token < 0.05:
            return candidate
        token -= 0.05
    return CAUSE_CODES[(CAUSE_CODES.index(cause) + 1) % len(CAUSE_CODES)]


class SimulatedTriageProvider:
    """Deterministic, label-reading stand-in with a modelled defect rate (fixture mode)."""

    name = "simulated_triage"
    mode = "simulated"

    def __init__(self, *, seed: int = 0) -> None:
        self.seed = seed
        self.calls = 0
        self.defects = 0

    def _schema_is_triage(self, req: ChatRequest) -> bool:
        if req.response_schema is None:
            return False
        properties = req.response_schema.get("properties", {})
        return "cause_code" in properties

    async def chat(self, req: ChatRequest) -> ChatResponse:
        self.calls += 1
        model = req.model
        if not self._schema_is_triage(req):
            return await self._plain(req)

        service, severity, cause = _evidence(req.user)
        if cause is None or severity is None:
            return self._answer(req, {"error": "no incident evidence"}, model, defect=False)

        retrieved = [match for match in _RUNBOOK.findall(req.user)]
        runbook = retrieved[0] if retrieved else None

        defect_rate = DEFECT_RATE.get(model, 0.34)
        has_enum_hint = _PROMPT_MARKERS["enum"] in req.system
        has_required_hint = _PROMPT_MARKERS["required"] in req.system
        draw = _unit(req.user, model, f"{req.temperature:.2f}", str(self.seed), "defect")
        defect = draw < defect_rate
        mode = int(_unit(req.user, model, "mode", str(self.seed)) * 4)
        if has_enum_hint and mode in (0, 1):
            defect = False  # the prompt removed the enum-shaped errors
        if has_required_hint and mode == 2:
            defect = False

        answer: dict[str, Any] = {
            "severity": severity,
            "service": service or SERVICES[0],
            "cause_code": cause,
            "runbook_id": runbook or "rb-9999-99",
            "first_actions": [
                f"Check {cause.replace('_', ' ')} on {service or SERVICES[0]}",
                "Page the service owner",
            ],
            "needs_human": severity in ("P1", "P2"),
            "confidence": 0.82,
        }
        if defect:
            self.defects += 1
            if mode == 0:
                answer["cause_code"] = _wrong_cause(
                    cause, _unit(req.user, model, "wrong", str(self.seed))
                )
            elif mode == 1:
                answer["severity"] = "P3" if severity != "P3" else "P2"
            elif mode == 2:
                answer.pop("confidence", None)
                answer.pop("first_actions", None)
            else:
                answer["runbook_id"] = "rb-0000-00"
        return self._answer(req, answer, model, defect=defect)

    async def _plain(self, req: ChatRequest) -> ChatResponse:
        """A non-triage request (for example a repair call) gets a plain JSON echo."""
        text = json.dumps({"ok": True})
        return ChatResponse(
            text=text,
            data={"ok": True},
            model=req.model,
            tokens_in=max(1, len(req.user) // 4),
            tokens_out=8,
            cost_usd=COST_USD.get(req.model, 0.0004) / 2,
            provider_mode="simulated",
            latency_ms=float(LATENCY_MS.get(req.model, 600) // 4),
        )

    def _answer(
        self, req: ChatRequest, answer: dict[str, Any], model: str, *, defect: bool
    ) -> ChatResponse:
        text = json.dumps(answer, ensure_ascii=False, sort_keys=True)
        return ChatResponse(
            text=text,
            data=answer,
            model=model,
            tokens_in=max(1, len(req.system + req.user) // 4),
            tokens_out=max(1, len(text) // 4),
            cost_usd=COST_USD.get(model, 0.0004),
            provider_mode="simulated",
            latency_ms=float(LATENCY_MS.get(model, 600)),
            structured_mode="json_object",
        )

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


__all__ = ["DEFECT_RATE", "SimulatedTriageProvider"]
