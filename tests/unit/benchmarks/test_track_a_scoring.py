"""Track A scoring against hand-computed expectations (AC-1.8).

Every case states the exact assertions that must fail, and the score is computed by hand from
the seven assertions in `score_item`. A change in scoring that moves these numbers is a
contract change, not a test fix.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from topoforge.benchmarks.common.protocol import Item
from topoforge.benchmarks.track_a.dataset import (
    DEV_COUNT,
    GOLDEN_COUNT,
    GOLDEN_PATH,
    generate,
    load_golden,
    load_split,
)
from topoforge.benchmarks.track_a.schema import LOAN_EXTRACTION
from topoforge.benchmarks.track_a.scoring import (
    normalize_name,
    normalize_registration_no,
    score_item,
)
from topoforge.ir.schema import validate_value


def _item(index: int = 2) -> Item:
    return load_golden()[index]


def _mutated(item: Item, mutate: Any) -> dict[str, Any]:
    output = copy.deepcopy(item.gold)
    mutate(output)
    return output


def test_golden_set_has_twenty_unique_items() -> None:
    items = load_golden()
    assert len(items) == GOLDEN_COUNT == 20
    assert len({item.item_id for item in items}) == 20
    assert all(item.meta["generator_seed"] for item in items)


def test_every_gold_label_validates_against_the_schema() -> None:
    for item in load_golden():
        outcome = validate_value(LOAN_EXTRACTION, item.gold, name="Gold")
        assert outcome.ok, (item.item_id, outcome.errors)


def test_perfect_extraction_passes_every_golden_item() -> None:
    for item in load_golden():
        score = score_item(item, item.gold)
        assert score.passed, (item.item_id, score.failed_names())
        assert score.score == pytest.approx(1.0)


def test_wrong_doc_type_fails_only_that_assertion() -> None:
    item = _item()
    output = _mutated(item, lambda value: value.__setitem__("doc_type", "financial_statement"))
    score = score_item(item, output)
    assert not score.passed
    assert score.failed_names() == ("field:doc_type",)
    assert score.score == pytest.approx(6 / 7)


def test_registration_number_is_compared_without_hyphens() -> None:
    item = _item()
    digits = normalize_registration_no(item.gold["borrower"]["business_registration_no"])
    output = _mutated(
        item,
        lambda value: value["borrower"].__setitem__("business_registration_no", digits),
    )
    score = score_item(item, output)
    assert score.passed, score.failed_names()


def test_legal_suffix_and_spacing_are_normalized_in_names() -> None:
    assert normalize_name("(주) 한빛 물산") == normalize_name("한빛물산")
    item = _item()
    short_name = normalize_name(item.gold["borrower"]["name"])
    output = _mutated(item, lambda value: value["borrower"].__setitem__("name", short_name))
    assert score_item(item, output).passed


def test_amount_off_by_a_factor_of_ten_fails_amounts() -> None:
    item = _item()
    output = _mutated(
        item,
        lambda value: value["amounts"][0].__setitem__("value", value["amounts"][0]["value"] * 10),
    )
    score = score_item(item, output)
    assert not score.passed
    assert score.failed_names() == ("field:amounts",)


def test_amount_period_mismatch_fails_amounts() -> None:
    item = _item()
    output = _mutated(item, lambda value: value["amounts"][0].__setitem__("period", "2025-Q4"))
    score = score_item(item, output)
    assert score.failed_names() == ("field:amounts",)


def test_extra_amount_lowers_precision_and_fails() -> None:
    item = _item()

    def add_extra(value: dict[str, Any]) -> None:
        value["amounts"].append(
            {"label": "penalty", "currency": "KRW", "value": 1.0, "period": "2026-Q1"}
        )

    score = score_item(item, _mutated(item, add_extra))
    assert score.failed_names() == ("field:amounts",)


def test_missing_covenant_fails_covenants() -> None:
    item = _item()
    output = _mutated(item, lambda value: value["covenants"].pop())
    score = score_item(item, output)
    assert score.failed_names() == ("field:covenants",)


def test_covenant_direction_is_part_of_the_match() -> None:
    item = _item()

    def flip(value: dict[str, Any]) -> None:
        value["covenants"][0]["direction"] = (
            "min" if value["covenants"][0]["direction"] == "max" else "max"
        )

    score = score_item(item, _mutated(item, flip))
    assert score.failed_names() == ("field:covenants",)


def test_wrong_risk_code_fails_flags_but_not_citations() -> None:
    item = _item()

    def swap_code(value: dict[str, Any]) -> None:
        value["risk_flags"][0]["code"] = "dns"

    score = score_item(item, _mutated(item, swap_code))
    assert score.failed_names() == ("field:risk_flags",)
    assert not score.passed


def test_hallucinated_quote_fails_citation_even_when_codes_match() -> None:
    item = _item()

    def corrupt_quote(value: dict[str, Any]) -> None:
        value["risk_flags"][0]["evidence"]["quote"] = "이 문장은 원문에 없다"

    score = score_item(item, _mutated(item, corrupt_quote))
    assert score.failed_names() == ("citation:risk_flags",)
    assert not score.passed
    citation = next(item for item in score.assertions if item.name == "citation:risk_flags")
    assert citation.code == "citation_not_found"


def test_page_out_of_range_invalidates_the_citation() -> None:
    item = _item()

    def bad_page(value: dict[str, Any]) -> None:
        value["risk_flags"][0]["evidence"]["page"] = 99

    score = score_item(item, _mutated(item, bad_page))
    assert score.failed_names() == ("citation:risk_flags",)


def test_missing_required_section_fails() -> None:
    item = _item()
    output = copy.deepcopy(item.gold)
    del output["risk_flags"]
    score = score_item(item, output)
    assert "field:risk_flags" in score.failed_names()
    assert not score.passed


def test_non_mapping_output_fails_without_raising() -> None:
    item = _item()
    score = score_item(item, {"unexpected": True})  # type: ignore[arg-type]
    assert not score.passed
    assert score.score == pytest.approx(
        sum(1 for assertion in score.assertions if assertion.ok) / len(score.assertions)
    )


def test_generator_is_deterministic() -> None:
    first = generate()
    second = generate()
    assert [item.item_id for item in first] == [item.item_id for item in second]
    assert [item.gold for item in first] == [item.gold for item in second]


def test_committed_golden_file_matches_the_generator() -> None:
    committed = load_golden()
    regenerated = generate()
    assert [item.gold for item in committed] == [item.gold for item in regenerated]
    assert GOLDEN_PATH.is_file()


def test_heldout_split_needs_an_explicit_opt_in() -> None:
    with pytest.raises(PermissionError):
        load_split("heldout")


def test_dev_split_is_generated_deterministically() -> None:
    first = load_split("dev")
    second = load_split("dev")
    assert len(first) == DEV_COUNT == 120
    assert [item.item_id for item in first][:2] == ["a_dev_001", "a_dev_002"]
    assert [item.gold for item in first] == [item.gold for item in second]
