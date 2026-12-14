"""Genome x items evaluation (SPEC §5.7, §5.9).

One genome, a list of items, one ``Metrics`` object. The genome is read-only here (N-6): the
executor receives a spec derived from it and nothing writes back.

Failures are accounted the way AGENTS §6.3 demands: an item whose run blows up is a *failed*
item with ``status="harness_error"``, never a silently dropped row. A cache hit reuses the
recorded cost in the metrics (so two runs of the same genome compare) but charges nothing to
the budget (so a resumed run does not pay twice).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from ..benchmarks.common.protocol import BenchTrack, Item, ItemScore
from ..errors import EvalError
from ..ir import Graph, TopologyGenome
from ..ir.types import TopoType
from ..runtime.executor import Executor
from ..runtime.ir_bridge import genome_spec
from ..runtime.provider import Provider
from ..runtime.spec import GraphSpec
from ..runtime.validate import validate_instance
from .budget import BudgetGuard
from .cache import EvalCache
from .dataset import item_digest, item_payload
from .metrics import Metrics, ProviderMode, SlaSpec, percentile
from .results import ItemResult

_PROVIDER_MODES: tuple[str, ...] = ("fixture", "replay", "real")


@dataclass(frozen=True)
class EvaluationResult:
    genome_id: str
    metrics: Metrics
    items: tuple[ItemResult, ...]
    item_evals: int
    budget_truncated: bool = False

    def failed_ids(self) -> tuple[str, ...]:
        return tuple(result.item_id for result in self.items if not result.passed)


def _provider_mode(provider: Provider) -> ProviderMode:
    if provider.mode not in _PROVIDER_MODES:
        raise EvalError(f"unknown provider mode '{provider.mode}'")
    return cast(ProviderMode, provider.mode)


def primary_output(graph: Graph) -> tuple[str, TopoType] | None:
    """The port scored as the workflow's answer: ``final`` when present, else the first."""
    if not graph.outputs:
        return None
    name = "final" if "final" in graph.outputs else sorted(graph.outputs)[0]
    ref = graph.outputs[name]
    node = graph.nodes.get(ref.node)
    if node is None:
        return None
    return name, node.outputs[ref.port]


def _scale_mismatch(expected: Any, got: Any) -> bool:
    def values(payload: Any) -> list[float]:
        if not isinstance(payload, Sequence) or isinstance(payload, str):
            return []
        out: list[float] = []
        for entry in payload:
            if isinstance(entry, Mapping):
                raw = entry.get("value")
                if isinstance(raw, int | float) and not isinstance(raw, bool) and raw:
                    out.append(float(raw))
        return out

    for left in values(expected):
        for right in values(got):
            if left == right:
                continue
            ratio = max(abs(left), abs(right)) / max(1e-12, min(abs(left), abs(right)))
            if 9.0 <= ratio <= 101.0:
                return True
    return False


def classify_failure(
    score: ItemScore, item: Item, output: Mapping[str, Any], *, schema_violation: bool
) -> str:
    """Deterministic failure class (SPEC §5.4). No model judges this."""
    if schema_violation:
        return "schema_invalid"
    for name in item.gold:
        if name not in output:
            return "missing_field"
    failed = score.failed_names()
    if not failed:
        return "unclassified"
    for assertion in score.assertions:
        if assertion.ok:
            continue
        if assertion.code == "citation_not_found":
            return "hallucinated_value"
        if assertion.name == "field:doc_type":
            return "wrong_enum"
    for assertion in score.assertions:
        if assertion.ok or assertion.name != "field:amounts":
            continue
        if _scale_mismatch(assertion.expected, assertion.got):
            return "unit_scale"
    if score.assertions and all(
        assertion.ok for assertion in score.assertions if assertion.name != "field:amounts"
    ):
        return "unit_scale"
    return "unclassified"


# The executor is shared with emitted services; only the spec type crosses this boundary.


class Evaluator:
    """Runs one genome over items, in process, with an optional cache and budget guard."""

    def __init__(
        self,
        *,
        provider: Provider,
        track: BenchTrack,
        sla: SlaSpec,
        cache: EvalCache | None = None,
        concurrency: int = 8,
        deadline_ms: int = 30_000,
        guard: BudgetGuard | None = None,
    ) -> None:
        self.provider = provider
        self.track = track
        self.sla = sla
        self.cache = cache
        self.concurrency = max(1, concurrency)
        self.deadline_ms = deadline_ms
        self.guard = guard

    async def evaluate(
        self,
        genome: TopologyGenome,
        items: Sequence[Item],
        *,
        repetition: int = 0,
    ) -> EvaluationResult:
        mode = _provider_mode(self.provider)
        spec = genome_spec(genome)
        results: list[ItemResult] = []
        executed = 0
        truncated = False
        for start in range(0, len(items), self.concurrency):
            if self.guard is not None and self.guard.exhausted:
                truncated = True
                break
            chunk = list(items[start : start + self.concurrency])
            async with asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(self._one(genome, spec, item, mode, repetition))
                    for item in chunk
                ]
            spent = 0.0
            ran_count = 0
            for task in tasks:
                result, ran = task.result()
                results.append(result)
                if ran:
                    executed += 1
                    ran_count += 1
                    spent += result.cost_usd
            if self.guard is not None:
                self.guard.charge(item_evals=ran_count, cost_usd=spent)
        return EvaluationResult(
            genome_id=genome.genome_id,
            metrics=aggregate(results, provider_mode=mode),
            items=tuple(results),
            item_evals=executed,
            budget_truncated=truncated,
        )

    async def _one(
        self,
        genome: TopologyGenome,
        spec: GraphSpec,
        item: Item,
        mode: ProviderMode,
        repetition: int,
    ) -> tuple[ItemResult, bool]:
        key: str | None = None
        if self.cache is not None:
            key = self.cache.key(
                genome_id=genome.genome_id,
                item_id=item.item_id,
                provider_mode=mode,
                repetition=repetition,
            )
            cached = self.cache.get(key)
            if cached is not None:
                return cached, False
        result = await self._run(genome, spec, item)
        if self.cache is not None and key is not None:
            self.cache.put(key, result)
        return result, True

    async def _run(self, genome: TopologyGenome, spec: GraphSpec, item: Item) -> ItemResult:
        output_spec = primary_output(genome.graph)
        payload = item_payload(genome.graph, item)
        executor = Executor(
            spec,
            provider=self.provider,
            model_policy={str(tier): name for tier, name in genome.model_policy.tiers.items()},
            deadline_ms=self.deadline_ms,
        )
        try:
            result = await asyncio.wait_for(
                executor.run(payload), timeout=self.deadline_ms / 1000.0 + 1.0
            )
        except Exception as exc:  # boundary: one item's failure is a row, not a crash
            return ItemResult(
                item_id=item.item_id,
                passed=False,
                score=0.0,
                latency_ms=0.0,
                planner_overhead_ms=0.0,
                cost_usd=0.0,
                tokens_in=0,
                tokens_out=0,
                schema_violation=False,
                status="harness_error",
                failure_class="harness_error",
                error=type(exc).__name__,
            )
        name = output_spec[0] if output_spec is not None else ""
        value = result.output.get(name)
        schema_violation = False
        if output_spec is not None and output_spec[1].kind != "any":
            schema_violation = not validate_instance(output_spec[1].to_json_schema(), value).ok
        scored = self.track.score(item, value if isinstance(value, Mapping) else {})
        llm_ms = sum(span.latency_ms for span in result.trace if span.kind == "llm")
        return ItemResult(
            item_id=item.item_id,
            passed=bool(scored.passed),
            score=float(scored.score),
            latency_ms=result.metrics.latency_ms,
            planner_overhead_ms=max(0.0, result.metrics.latency_ms - llm_ms),
            cost_usd=result.metrics.cost_usd,
            tokens_in=result.metrics.tokens_in,
            tokens_out=result.metrics.tokens_out,
            schema_violation=schema_violation,
            status="ok",
            failure_class=(
                "unclassified"
                if scored.passed
                else classify_failure(
                    scored,
                    item,
                    value if isinstance(value, Mapping) else {},
                    schema_violation=schema_violation,
                )
            ),
        )


def aggregate(results: Sequence[ItemResult], *, provider_mode: ProviderMode) -> Metrics:
    """Aggregate item rows into ``Metrics`` (SPEC §5.9)."""
    count = len(results)
    if count == 0:
        return Metrics(provider_mode=provider_mode, n_items=0)
    return Metrics(
        provider_mode=provider_mode,
        n_items=count,
        pass_rate=sum(1 for result in results if result.passed) / count,
        p95_latency_ms=percentile([result.latency_ms for result in results], 0.95),
        p95_planner_overhead_ms=percentile(
            [result.planner_overhead_ms for result in results], 0.95
        ),
        cost_usd_per_run=sum(result.cost_usd for result in results) / count,
        tokens_in_per_run=sum(result.tokens_in for result in results) / count,
        tokens_out_per_run=sum(result.tokens_out for result in results) / count,
        schema_violation_rate=sum(1 for result in results if result.schema_violation) / count,
    )


__all__ = [
    "EvaluationResult",
    "Evaluator",
    "aggregate",
    "classify_failure",
    "item_digest",
    "primary_output",
]
