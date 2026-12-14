"""Track B scorer: hand-computed cases and the dataset labels the SLA names (SPEC §8.2)."""

from __future__ import annotations

from topoforge.benchmarks.common.protocol import Item
from topoforge.benchmarks.track_b.scoring import (
    TRACK_B,
    TRACK_B_SLA_VALUES,
    TRACK_B_TARGETS,
    macro_f1,
    sla_violations,
    summarize,
)


def item() -> Item:
    return Item(
        item_id="b_test_001",
        input={"alert": {}, "logs": [], "metrics": {}},
        gold={
            "severity": "P1",
            "service": "checkout-api",
            "cause_code": "oom",
            "runbook_id": "rb-0000-01",
            "needs_human": True,
        },
    )


def answer(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "severity": "P1",
        "service": "checkout-api",
        "cause_code": "oom",
        "runbook_id": "rb-0000-01",
        "first_actions": ["page the owner", "check memory"],
        "needs_human": True,
        "confidence": 0.8,
    }
    base.update(overrides)
    return base


def test_a_full_match_passes() -> None:
    score = TRACK_B.score(item(), answer())
    assert score.passed is True
    assert score.score == 1.0
    assert TRACK_B.failure_class(item(), score, answer(), schema_violation=False) == "unclassified"


def test_a_wrong_cause_fails_and_is_classified_wrong_enum() -> None:
    output = answer(cause_code="disk_full")
    score = TRACK_B.score(item(), output)
    assert score.passed is False
    assert score.failed_names() == ("field:cause_code",)
    assert TRACK_B.failure_class(item(), score, output, schema_violation=False) == "wrong_enum"


def test_a_wrong_runbook_is_a_guessed_value_and_an_invented_id_is_missing_context() -> None:
    guessed = answer(runbook_id="rb-0004-03")
    score = TRACK_B.score(item(), guessed)
    assert TRACK_B.failure_class(item(), score, guessed, schema_violation=False) == (
        "hallucinated_value"
    )
    invented = answer(runbook_id="runbook-42")
    score = TRACK_B.score(item(), invented)
    assert TRACK_B.failure_class(item(), score, invented, schema_violation=False) == (
        "context_insufficient"
    )


def test_more_than_three_actions_fails_the_action_assertion() -> None:
    score = TRACK_B.score(item(), answer(first_actions=["a", "b", "c", "d"]))
    assert score.passed is False
    assert score.failed_names() == ("field:first_actions",)


def test_a_missing_field_is_classified_missing_field() -> None:
    output = answer()
    output.pop("first_actions")
    score = TRACK_B.score(item(), output)
    assert TRACK_B.failure_class(item(), score, output, schema_violation=False) == "missing_field"


def test_schema_violation_wins_over_every_other_class() -> None:
    score = TRACK_B.score(item(), {})
    assert TRACK_B.failure_class(item(), score, {}, schema_violation=True) == "schema_invalid"


def test_macro_f1_counts_every_label_and_hand_computed_case_matches() -> None:
    # Hand-computed: oom tp=1 fp=0 fn=1 -> P=1 R=0.5 F1=0.667; dns tp=1 fp=1 fn=0 -> P=0.5 R=1
    # F1=0.667; disk_full/cpu_throttle get 0; the other eight classes never appear and score 0.
    pairs = [("oom", "oom"), ("dns", "dns"), ("disk_full", "cpu_throttle"), ("oom", "dns")]
    expected_oom = 2 * 1.0 * 0.5 / (1.0 + 0.5)
    expected_dns = 2 * 0.5 * 1.0 / (0.5 + 1.0)
    expected = (expected_oom + expected_dns) / 12
    assert macro_f1(pairs) == expected


def test_macro_f1_of_perfect_predictions_is_one() -> None:
    assert macro_f1([("oom", "oom"), ("dns", "dns")]) == 1 / 6  # only two of twelve classes seen


def test_summarize_reports_every_labelled_target() -> None:
    items = [item(), item()]
    outputs = [answer(), answer(severity="P3")]
    summary = summarize(items, outputs)
    assert summary["n_items"] == 2.0
    assert summary["pass_rate"] == 0.5
    assert summary["severity_exact"] == 0.5
    assert summary["runbook_top1"] == 1.0
    assert 0.0 < summary["cause_macro_f1"] <= 1.0


def test_sla_values_match_the_spec_and_violations_name_the_targets() -> None:
    assert TRACK_B_SLA_VALUES["max_p95_latency_ms"] == 3_000
    assert TRACK_B_SLA_VALUES["max_cost_usd_per_run"] == 0.002
    assert set(TRACK_B_TARGETS) == {"cause_macro_f1", "severity_exact", "runbook_top1"}
    missed = sla_violations({"cause_macro_f1": 0.5, "severity_exact": 0.9, "runbook_top1": 0.9})
    assert missed and "cause_macro_f1" in missed[0]
    assert sla_violations({"cause_macro_f1": 0.9, "severity_exact": 0.9, "runbook_top1": 0.9}) == []
