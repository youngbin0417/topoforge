"""Evaluation accounting: failures are rows, schema breaches are counted, p95 is nearest-rank."""

from __future__ import annotations

import asyncio

from tests.scripted import ScriptedProvider
from topoforge.benchmarks.common.protocol import Item
from topoforge.benchmarks.track_a.scoring import TRACK_A
from topoforge.eval.metrics import SlaSpec
from topoforge.eval.results import ItemResult
from topoforge.eval.runner import Evaluator, aggregate, classify_failure, primary_output
from topoforge.runtime.provider import ChatRequest, ChatResponse
from topoforge.seeds import seed_verified


class ExplodingProvider:
    """A provider that fails every call, so the harness-error path is exercised for real."""

    name = "exploding"
    mode = "fixture"

    async def chat(self, req: ChatRequest) -> ChatResponse:
        raise RuntimeError("upstream exploded")

    async def health(self) -> bool:
        return False

    async def aclose(self) -> None:
        return None


def _evaluator(provider: object) -> Evaluator:
    return Evaluator(
        provider=provider,  # type: ignore[arg-type]
        track=TRACK_A,
        sla=SlaSpec(),
        concurrency=3,
        deadline_ms=2_000,
    )


def test_a_failed_run_is_a_failed_item_not_a_missing_row(small_items: list[Item]) -> None:
    result = asyncio.run(_evaluator(ExplodingProvider()).evaluate(seed_verified(), small_items[:4]))
    assert result.metrics.n_items == 4
    assert result.metrics.pass_rate == 0.0
    assert all(item.status == "harness_error" for item in result.items)
    assert all(item.failure_class == "harness_error" for item in result.items)
    assert all(item.error for item in result.items)


def test_scoring_counts_schema_violations_separately_from_pass_rate(
    small_items: list[Item],
) -> None:
    result = asyncio.run(
        _evaluator(ScriptedProvider(small_items)).evaluate(seed_verified(), small_items)
    )
    violated = [item for item in result.items if item.schema_violation]
    assert violated, "the scripted provider must produce at least one schema miss"
    assert result.metrics.schema_violation_rate == len(violated) / len(result.items)
    for item in violated:
        if not item.passed:
            assert item.failure_class == "schema_invalid"


def test_a_cache_hit_keeps_its_cost_but_is_not_charged_twice(small_items: list[Item]) -> None:
    from topoforge.eval.budget import BudgetGuard
    from topoforge.eval.cache import EvalCache

    guard = BudgetGuard(max_item_evals=10_000, max_usd=100.0, max_usd_per_generation=100.0)
    evaluator = Evaluator(
        provider=ScriptedProvider(small_items),
        track=TRACK_A,
        sla=SlaSpec(),
        cache=EvalCache(seed=0),
        concurrency=3,
        deadline_ms=5_000,
        guard=guard,
    )
    genome = seed_verified()
    first = asyncio.run(evaluator.evaluate(genome, small_items[:6]))
    spent_first = guard.item_evals
    second = asyncio.run(evaluator.evaluate(genome, small_items[:6]))
    assert first.metrics.cost_usd_per_run == second.metrics.cost_usd_per_run
    assert second.item_evals == 0
    assert guard.item_evals == spent_first


def test_aggregate_uses_nearest_rank_and_marks_the_condition() -> None:
    items = [
        ItemResult(
            item_id=f"i{index}",
            passed=index % 2 == 0,
            score=0.5 * (index % 2),
            latency_ms=float(100 + 10 * index),
            planner_overhead_ms=float(index),
            cost_usd=0.001 * index,
            tokens_in=10 * index,
            tokens_out=index,
            schema_violation=index == 0,
            status="ok",
            failure_class="unclassified",
        )
        for index in range(10)
    ]
    metrics = aggregate(items, provider_mode="fixture")
    assert metrics.n_items == 10
    assert metrics.pass_rate == 0.5
    assert metrics.p95_latency_ms == 190.0
    assert metrics.schema_violation_rate == 0.1
    assert metrics.cost_usd_per_run == 0.0045
    assert metrics.provider_mode == "fixture"
    assert metrics.latency_source == "inproc"


def test_primary_output_prefers_final_then_sorts() -> None:
    name, topo = primary_output(seed_verified().graph)  # type: ignore[misc]
    assert name == "final"
    assert topo.kind == "object"


def test_failure_classification_is_deterministic(small_items: list[Item]) -> None:
    result = asyncio.run(
        _evaluator(ScriptedProvider(small_items)).evaluate(seed_verified(), small_items)
    )
    classes = {item.failure_class for item in result.items if not item.passed}
    assert classes <= {
        "schema_invalid",
        "missing_field",
        "hallucinated_value",
        "unit_scale",
        "wrong_enum",
        "harness_error",
        "unclassified",
    }
    assert "harness_error" not in classes


def test_classify_failure_reads_the_assertions() -> None:
    from topoforge.benchmarks.common.protocol import Assertion, ItemScore

    item = Item(item_id="x", input={}, gold={"doc_type": "loan_application", "amounts": []})
    score = ItemScore(
        assertions=(Assertion(name="citation:risk_flags", ok=False, code="citation_not_found"),),
        passed=False,
        score=0.0,
    )
    assert classify_failure(
        score, item, {"doc_type": "loan_application"}, schema_violation=False
    ) == ("missing_field")
    assert (
        classify_failure(score, item, DictWithAmounts(), schema_violation=False)
        == "hallucinated_value"
    )


class DictWithAmounts(dict):  # type: ignore[type-arg]
    """An output that has every gold key, so the citation rule is the one that fires."""

    def __init__(self) -> None:
        super().__init__(doc_type="loan_application", amounts=[])
