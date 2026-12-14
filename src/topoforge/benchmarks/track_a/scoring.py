"""Track A scoring: field-level comparison and citation validity (SPEC §8.1).

Pure by construction: no provider, no clock, no file access. `passed` follows the SPEC rule —
required fields exact (doc_type, borrower, amounts, risk_flags) and every citation valid.
Covenants and citations are reported as assertions so a trace can name what failed.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..common.protocol import Assertion, Item, ItemScore

_BRACKETED_FORMS = re.compile(r"\((?:주|유|사|재)\)")
_PREFIX_FORMS = ("주식회사", "유한회사", "유한책임회사", "사단법인", "재단법인")
_TRAILING_FORMS = (
    "co.,ltd.",
    "co.,ltd",
    "co., ltd.",
    "co., ltd",
    "co.ltd.",
    "co.ltd",
    "company",
    "corp.",
    "corp",
    "inc.",
    "inc",
    "ltd.",
    "ltd",
)


def normalize_registration_no(value: Any) -> str:
    return re.sub(r"\D", "", str(value))


def normalize_name(value: Any) -> str:
    text = str(value).lower()
    text = re.sub(r"\s+", "", text)
    text = _BRACKETED_FORMS.sub("", text)
    text = re.sub(r"[()\[\].,']", "", text)
    changed = True
    while changed:
        changed = False
        for prefix in _PREFIX_FORMS:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix) :]
                changed = True
        for suffix in _TRAILING_FORMS:
            if text.endswith(suffix) and len(text) > len(suffix):
                text = text[: -len(suffix)]
                changed = True
    return text


def normalize_period(value: Any) -> str:
    return re.sub(r"\s+", "", str(value)).lower()


def normalize_quote(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def _close(left: Any, right: Any, tolerance: float = 1e-6) -> bool:
    try:
        a = float(left)
        b = float(right)
    except (TypeError, ValueError):
        return False
    return abs(a - b) <= tolerance * max(1.0, abs(a), abs(b))


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, Sequence) and not isinstance(value, str) else []


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _f1(true_positives: int, predicted: int, gold: int) -> float:
    if predicted == 0 and gold == 0:
        return 1.0
    if predicted == 0 or gold == 0:
        return 0.0
    precision = true_positives / predicted
    recall = true_positives / gold
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def _amount_f1(gold_amounts: Any, predicted_amounts: Any) -> float:
    gold = _as_list(gold_amounts)
    predicted = _as_list(predicted_amounts)
    matches = 0
    unmatched = list(predicted)
    for expected in gold:
        expected_map = _as_mapping(expected)
        key = (
            str(expected_map.get("label", "")).strip().lower(),
            str(expected_map.get("currency", "")).strip().upper(),
        )
        for candidate in unmatched:
            candidate_map = _as_mapping(candidate)
            candidate_key = (
                str(candidate_map.get("label", "")).strip().lower(),
                str(candidate_map.get("currency", "")).strip().upper(),
            )
            if candidate_key != key:
                continue
            value_ok = _close(candidate_map.get("value"), expected_map.get("value"))
            period_ok = normalize_period(candidate_map.get("period", "")) == normalize_period(
                expected_map.get("period", "")
            )
            if value_ok and period_ok:
                matches += 1
                unmatched.remove(candidate)
                break
    return _f1(matches, len(predicted), len(gold))


def _covenant_f1(gold_covenants: Any, predicted_covenants: Any) -> float:
    gold = _as_list(gold_covenants)
    predicted = _as_list(predicted_covenants)
    matches = 0
    unmatched = list(predicted)
    for expected in gold:
        expected_map = _as_mapping(expected)
        clause = str(expected_map.get("clause_id", "")).strip().lower()
        for candidate in unmatched:
            candidate_map = _as_mapping(candidate)
            if str(candidate_map.get("clause_id", "")).strip().lower() != clause:
                continue
            if not _close(candidate_map.get("threshold"), expected_map.get("threshold")):
                continue
            if (
                str(candidate_map.get("direction", "")).strip().lower()
                != str(expected_map.get("direction", "")).strip().lower()
            ):
                continue
            matches += 1
            unmatched.remove(candidate)
            break
    return _f1(matches, len(predicted), len(gold))


def _risk_code_f1(gold_flags: Any, predicted_flags: Any) -> float:
    gold_codes = [str(_as_mapping(flag).get("code", "")).strip() for flag in _as_list(gold_flags)]
    predicted_codes = [
        str(_as_mapping(flag).get("code", "")).strip() for flag in _as_list(predicted_flags)
    ]
    matches = len(set(gold_codes) & set(predicted_codes))
    return _f1(matches, len(set(predicted_codes)), len(set(gold_codes)))


def _citation_validity(pages: Any, flags: Any) -> tuple[float, list[str]]:
    page_list = [normalize_quote(page) for page in _as_list(pages)]
    flags_list = _as_list(flags)
    if not flags_list:
        return 1.0, []
    valid = 0
    problems: list[str] = []
    for flag in flags_list:
        evidence = _as_mapping(_as_mapping(flag).get("evidence"))
        page_index = evidence.get("page")
        quote = normalize_quote(evidence.get("quote", ""))
        if not isinstance(page_index, int) or not 0 <= page_index < len(page_list):
            problems.append(f"page index {page_index!r} out of range")
            continue
        if not quote:
            problems.append("empty quote")
            continue
        if quote in page_list[page_index]:
            valid += 1
        else:
            problems.append(f"quote not found on page {page_index}")
    return valid / len(flags_list), problems


def score_item(item: Item, output: Mapping[str, Any]) -> ItemScore:
    gold = item.gold
    predicted = _as_mapping(output)
    assertions: list[Assertion] = []

    def check(
        name: str,
        ok: bool,
        *,
        expected: Any = None,
        got: Any = None,
        code: str = "",
    ) -> bool:
        assertions.append(Assertion(name=name, ok=ok, expected=expected, got=got, code=code))
        return ok

    doc_type_ok = check(
        "field:doc_type",
        predicted.get("doc_type") == gold.get("doc_type"),
        expected=gold.get("doc_type"),
        got=predicted.get("doc_type"),
        code="exact_mismatch",
    )

    expected_borrower = _as_mapping(gold.get("borrower"))
    actual_borrower = _as_mapping(predicted.get("borrower"))
    regno_ok = check(
        "field:borrower.business_registration_no",
        normalize_registration_no(actual_borrower.get("business_registration_no", ""))
        == normalize_registration_no(expected_borrower.get("business_registration_no", "")),
        expected=expected_borrower.get("business_registration_no"),
        got=actual_borrower.get("business_registration_no"),
        code="normalized_mismatch",
    )
    name_ok = check(
        "field:borrower.name",
        normalize_name(actual_borrower.get("name", ""))
        == normalize_name(expected_borrower.get("name", "")),
        expected=expected_borrower.get("name"),
        got=actual_borrower.get("name"),
        code="normalized_mismatch",
    )

    amounts_f1 = _amount_f1(gold.get("amounts"), predicted.get("amounts"))
    amounts_ok = check(
        "field:amounts",
        amounts_f1 == 1.0,
        expected=gold.get("amounts"),
        got=predicted.get("amounts"),
        code="f1_below_1",
    )

    covenants_f1 = _covenant_f1(gold.get("covenants"), predicted.get("covenants"))
    check(
        "field:covenants",
        covenants_f1 == 1.0,
        expected=gold.get("covenants"),
        got=predicted.get("covenants"),
        code="f1_below_1",
    )

    flags_f1 = _risk_code_f1(gold.get("risk_flags"), predicted.get("risk_flags"))
    flags_ok = check(
        "field:risk_flags",
        flags_f1 == 1.0,
        expected=[_as_mapping(flag).get("code") for flag in _as_list(gold.get("risk_flags"))],
        got=[_as_mapping(flag).get("code") for flag in _as_list(predicted.get("risk_flags"))],
        code="f1_below_1",
    )

    citation_ratio, citation_problems = _citation_validity(
        item.input.get("pages"), predicted.get("risk_flags")
    )
    check(
        "citation:risk_flags",
        citation_ratio == 1.0,
        expected="every quote is a substring of the cited page",
        got=citation_problems or "all valid",
        code="citation_not_found",
    )

    passed = bool(doc_type_ok and regno_ok and name_ok and amounts_ok and flags_ok) and (
        citation_ratio == 1.0
    )
    score = sum(1 for assertion in assertions if assertion.ok) / len(assertions)
    return ItemScore(assertions=tuple(assertions), passed=passed, score=score)


class TrackA:
    track_id = "a"

    def schema(self) -> Any:
        from .schema import LOAN_EXTRACTION

        return LOAN_EXTRACTION

    def score(self, item: Item, output: Mapping[str, Any]) -> ItemScore:
        return score_item(item, output)


TRACK_A = TrackA()

# SPEC §8.1 SLA, as values: the benchmark layer may not import ``eval.metrics``.
TRACK_A_SLA_VALUES: dict[str, float] = {
    "min_pass_rate": 0.95,
    "max_p95_latency_ms": 20_000,
    "max_cost_usd_per_run": 0.03,
    "max_schema_violation_rate": 0.005,
}

__all__ = [
    "TRACK_A",
    "TRACK_A_SLA_VALUES",
    "TrackA",
    "normalize_name",
    "normalize_period",
    "normalize_quote",
    "normalize_registration_no",
    "score_item",
]
