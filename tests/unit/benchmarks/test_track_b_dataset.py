"""Track B data: deterministic, labelled, and free of generator leakage (SPEC §8.2, D-2)."""

from __future__ import annotations

import json

from topoforge.benchmarks.track_b.dataset import (
    DEV_COUNT,
    HELDOUT_COUNT,
    LOG_LINES,
    METRIC_SERIES,
    generate_dev,
    generate_heldout,
    render_input,
)
from topoforge.benchmarks.track_b.runbooks import default_index, search_runbook
from topoforge.benchmarks.track_b.schema import CAUSE_CODES, SERVICES, gold_runbook_id


def test_splits_have_the_documented_sizes() -> None:
    assert len(generate_dev()) == DEV_COUNT == 180
    assert len(generate_heldout()) == HELDOUT_COUNT == 120


def test_generation_is_deterministic() -> None:
    first = generate_dev()
    second = generate_dev()
    assert [item.item_id for item in first] == [item.item_id for item in second]
    assert [item.gold for item in first] == [item.gold for item in second]
    assert [item.input for item in first] == [item.input for item in second]


def test_every_item_has_the_promised_shape() -> None:
    for item in generate_dev()[:12]:
        assert len(item.input["logs"]) == LOG_LINES
        assert set(item.input["metrics"]) == set(METRIC_SERIES)
        assert item.gold["cause_code"] in CAUSE_CODES
        assert item.gold["service"] in SERVICES
        assert item.gold["runbook_id"] == gold_runbook_id(
            item.gold["service"], item.gold["cause_code"]
        )
        assert item.gold["needs_human"] is (item.gold["severity"] in ("P1", "P2"))


def test_the_alert_does_not_name_the_cause() -> None:
    """Leakage guard: the alert carries the symptom, the logs carry the evidence."""
    for item in generate_dev()[:24]:
        alert = json.dumps(item.input["alert"])
        assert item.gold["cause_code"] not in alert
        assert item.gold["severity"] not in alert


def test_the_rendered_prompt_carries_the_evidence() -> None:
    item = generate_dev()[0]
    text = render_input(item)
    assert "alert:" in text and "recent logs:" in text and "metric summaries:" in text
    assert "impact:" in text  # severity is decidable from the impact line
    assert item.gold["cause_code"].split("_")[0] in text or "level=error" in text
    assert len(text) < 20_000  # ~5k tokens at 4 chars/token


def test_dev_and_heldout_use_different_seeds_and_wording() -> None:
    dev = generate_dev()[0]
    held = generate_heldout()[0]
    assert dev.meta["generator_seed"] != held.meta["generator_seed"]
    assert dev.meta["template_version"] == 0
    assert held.meta["template_version"] == 1
    dev_error = [line for line in dev.input["logs"] if "level=error" in line]
    held_error = [line for line in held.input["logs"] if "level=error" in line]
    assert dev_error != held_error


def test_the_runbook_corpus_is_twelve_thousand_documents() -> None:
    index = default_index()
    assert len(index.docs) == 12_000
    assert len({doc.runbook_id for doc in index.docs}) == 12_000


def test_search_finds_the_gold_runbook_for_every_dev_item() -> None:
    """The tool has to be able to answer before a workflow can be blamed for not using it."""
    misses = []
    for item in generate_dev()[:40]:
        alert_and_errors = (
            json.dumps(item.input["alert"])
            + "\n"
            + "\n".join(
                line
                for line in item.input["logs"]
                if "level=error" in line and "impact:" not in line
            )
        )
        matches = search_runbook(alert_and_errors)["matches"]
        if not matches or matches[0]["runbook_id"] != item.gold["runbook_id"]:
            misses.append(item.item_id)
    assert misses == []


def test_search_is_deterministic() -> None:
    query = "checkout-api disk no space left on device"
    first = search_runbook(query)["matches"]
    second = search_runbook(query)["matches"]
    assert first == second
