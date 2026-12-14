"""Track B scorer: pure functions, no model calls (SPEC §8.0, §8.2, §5.9).

``passed`` needs the three labels a triage answer is judged on — severity, cause and runbook —
plus a usable action list. ``cause macro-F1``, ``severity exact`` and ``runbook top-1`` are
dataset-level numbers the SLA names, so they are computed here from gold/pred pairs and reported
with ``provider_mode`` and ``n_items`` like every other number (AGENTS §6.1).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ...ir.types import TopoType
from ..common.protocol import Assertion, Item, ItemScore
from .schema import CAUSE_CODES, INCIDENT_TRIAGE

# SPEC §8.2: p95 <= 3,000 ms (sequential, concurrency 1), cost <= $0.002, plus labelled targets.
# Values, not ``SlaSpec``: the benchmark layer may not import the evaluation layer (layering
# contract); ``evolution.tracks`` turns them into the spec the engine uses.
TRACK_B_SLA_VALUES: dict[str, float] = {
    "min_pass_rate": 0.80,
    "max_p95_latency_ms": 3_000,
    "max_cost_usd_per_run": 0.002,
    "max_schema_violation_rate": 0.005,
}
TRACK_B_TARGETS: dict[str, float] = {
    "cause_macro_f1": 0.80,
    "severity_exact": 0.85,
    "runbook_top1": 0.85,
}


def _text(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _actions(value: Any) -> Assertion:
    if not isinstance(value, list):
        return Assertion("field:first_actions", False, expected="1..3 strings", got=type(value))
    cleaned = [item for item in value if isinstance(item, str) and item.strip()]
    ok = bool(cleaned) and len(cleaned) <= 3
    return Assertion("field:first_actions", ok, expected="1..3 strings", got=len(cleaned))


class TrackB:
    """The Track B benchmark: schema, pure scorer, failure classes, dataset summary."""

    track_id = "b"

    def schema(self) -> TopoType:
        return INCIDENT_TRIAGE

    def score(self, item: Item, output: Mapping[str, Any]) -> ItemScore:
        gold = item.gold
        got_severity = str(output.get("severity", ""))
        got_cause = str(output.get("cause_code", ""))
        got_runbook = str(output.get("runbook_id", ""))
        assertions = (
            Assertion(
                "field:severity",
                got_severity == gold["severity"],
                expected=gold["severity"],
                got=got_severity,
                code="wrong_enum",
            ),
            Assertion(
                "field:cause_code",
                got_cause == gold["cause_code"],
                expected=gold["cause_code"],
                got=got_cause,
                code="wrong_enum",
            ),
            Assertion(
                "field:runbook_id",
                got_runbook == gold["runbook_id"],
                expected=gold["runbook_id"],
                got=got_runbook,
                code="runbook_miss",
            ),
            _actions(output.get("first_actions")),
        )
        passed = all(assertion.ok for assertion in assertions)
        earned = sum(1 for assertion in assertions if assertion.ok) / len(assertions)
        return ItemScore(assertions=assertions, passed=passed, score=earned)

    def summarize(
        self, items: Sequence[Item], outputs: Sequence[Mapping[str, Any]]
    ) -> dict[str, float]:
        """Dataset labels the SLA names (macro-F1, severity exact, runbook top-1)."""
        return summarize(items, outputs)

    def failure_class(
        self,
        item: Item,
        score: ItemScore,
        output: Mapping[str, Any],
        *,
        schema_violation: bool,
    ) -> str:
        """Deterministic class for the 8-way taxonomy of SPEC §5.4."""
        if schema_violation:
            return "schema_invalid"
        for name in ("severity", "cause_code", "runbook_id", "first_actions"):
            if name not in output:
                return "missing_field"
        failed = {assertion.name for assertion in score.assertions if not assertion.ok}
        if not failed:
            return "unclassified"
        if "field:first_actions" in failed:
            return "missing_field"
        runbook = str(output.get("runbook_id", ""))
        if "field:runbook_id" in failed:
            known = runbook.startswith("rb-")
            return "hallucinated_value" if known else "context_insufficient"
        if "field:cause_code" in failed and _text(output.get("cause_code")) not in CAUSE_CODES:
            return "wrong_enum"
        return "wrong_enum"


def macro_f1(pairs: Sequence[tuple[str, str]], labels: Sequence[str] = CAUSE_CODES) -> float:
    """Unweighted mean F1 over the label set; absent classes count as zero (SPEC §8.2)."""
    if not pairs:
        return 0.0
    scores: list[float] = []
    for label in labels:
        true_positive = sum(1 for gold, pred in pairs if gold == label and pred == label)
        false_positive = sum(1 for gold, pred in pairs if gold != label and pred == label)
        false_negative = sum(1 for gold, pred in pairs if gold == label and pred != label)
        if true_positive == 0 and (false_positive or false_negative):
            scores.append(0.0)
            continue
        if true_positive == 0:
            scores.append(0.0)
            continue
        precision = true_positive / (true_positive + false_positive)
        recall = true_positive / (true_positive + false_negative)
        scores.append(2 * precision * recall / (precision + recall))
    return sum(scores) / len(scores)


def summarize(items: Sequence[Item], outputs: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Dataset-level numbers Track B's SLA is written against."""
    if len(items) != len(outputs) or not items:
        return {"cause_macro_f1": 0.0, "severity_exact": 0.0, "runbook_top1": 0.0, "n_items": 0.0}
    tracker = TrackB()
    pairs = [
        (str(item.gold["cause_code"]), str(out.get("cause_code", "")))
        for item, out in zip(items, outputs, strict=True)
    ]
    severity_exact = sum(
        1
        for item, out in zip(items, outputs, strict=True)
        if out.get("severity") == item.gold["severity"]
    ) / len(items)
    runbook_top1 = sum(
        1
        for item, out in zip(items, outputs, strict=True)
        if out.get("runbook_id") == item.gold["runbook_id"]
    ) / len(items)
    passed = sum(
        1 for item, out in zip(items, outputs, strict=True) if tracker.score(item, out).passed
    ) / len(items)
    return {
        "n_items": float(len(items)),
        "pass_rate": passed,
        "cause_macro_f1": macro_f1(pairs),
        "severity_exact": severity_exact,
        "runbook_top1": runbook_top1,
    }


def sla_violations(summary: Mapping[str, float]) -> list[str]:
    """Which labelled Track B targets a summary misses (empty means all met)."""
    return [
        f"{name} {summary.get(name, 0.0):.3f} < {target:.2f}"
        for name, target in TRACK_B_TARGETS.items()
        if summary.get(name, 0.0) < target
    ]


TRACK_B = TrackB()

__all__ = [
    "TRACK_B",
    "TRACK_B_SLA_VALUES",
    "TRACK_B_TARGETS",
    "TrackB",
    "macro_f1",
    "sla_violations",
    "summarize",
]
