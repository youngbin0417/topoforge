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
from pathlib import Path
from typing import Any, cast

from ..benchmarks.common.protocol import BenchTrack, Item, ItemScore
from ..errors import EvalError
from ..ir import Graph, TopologyGenome
from ..ir.types import TopoType
from ..runtime.executor import Executor
from ..runtime.ir_bridge import genome_spec
from ..runtime.provider import Provider
from ..runtime.spec import GraphSpec
from ..runtime.tools import ToolRegistry
from ..runtime.validate import validate_instance
from .budget import BudgetGuard
from .cache import EvalCache
from .dataset import item_digest, item_payload
from .metrics import Metrics, ProviderMode, SlaSpec, percentile
from .results import ItemResult, SpanRecord
from .sandbox import job_for
from .sandbox import run as run_in_sandbox

_PROVIDER_MODES: tuple[str, ...] = ("fixture", "replay", "real", "simulated")


@dataclass(frozen=True)
class EvaluationResult:
    genome_id: str
    metrics: Metrics
    items: tuple[ItemResult, ...]
    item_evals: int
    budget_truncated: bool = False
    # Only filled when ``evaluate(record_outputs=True)``: bench needs the answers themselves to
    # compute dataset-level labels (Track B's macro-F1), while evolution never keeps them.
    outputs: tuple[Mapping[str, Any], ...] = ()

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


def classify_for_track(
    track: BenchTrack,
    score: ItemScore,
    item: Item,
    output: Mapping[str, Any],
    *,
    schema_violation: bool,
) -> str:
    """Ask the track for its deterministic failure class, else fall back to Track A's rules."""
    classifier = getattr(track, "failure_class", None)
    if callable(classifier):
        return str(classifier(item, score, output, schema_violation=schema_violation))
    return classify_failure(score, item, output, schema_violation=schema_violation)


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
        tools: ToolRegistry | None = None,
        sandbox: bool = False,
        sandbox_root: Path | None = None,
    ) -> None:
        self.provider = provider
        self.track = track
        self.sla = sla
        self.cache = cache
        self.concurrency = max(1, concurrency)
        self.deadline_ms = deadline_ms
        self.guard = guard
        self.tools = tools
        self.sandbox = sandbox
        self.sandbox_root = sandbox_root or Path("runs") / "sandbox"
        if sandbox and provider.mode not in ("fixture", "simulated"):
            raise EvalError(
                "sandbox evaluation needs a serializable provider (fixture or simulated); "
                f"got '{provider.mode}'"
            )
        self._record: dict[str, dict[str, Any]] | None = None

    async def evaluate(
        self,
        genome: TopologyGenome,
        items: Sequence[Item],
        *,
        repetition: int = 0,
        record_outputs: bool = False,
        preparation: bool = False,
    ) -> EvaluationResult:
        """Run one genome over ``items``.

        ``preparation`` marks work that a generation needs before its rung ladder — the candidate
        probe (SPEC §5.6.1). It is charged to the run like any other evaluation (AGENTS §6.3) but
        not to the generation's ladder budget, so a generation cannot be starved by its own
        preparation (SPEC §5.11).
        """
        mode = _provider_mode(self.provider)
        spec = genome_spec(genome)
        self._record = {} if record_outputs else None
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
                self.guard.charge(
                    item_evals=ran_count, cost_usd=spent, per_generation=not preparation
                )
        recorded = self._record
        return EvaluationResult(
            genome_id=genome.genome_id,
            metrics=aggregate(results, provider_mode=mode),
            items=tuple(results),
            item_evals=executed,
            budget_truncated=truncated,
            outputs=(
                tuple(recorded.get(item.item_id, {}) for item in items[: len(results)])
                if recorded is not None
                else ()
            ),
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
        payload = item_payload(genome.graph, item, track=self.track.track_id)
        name = output_spec[0] if output_spec is not None else ""
        if self.sandbox:
            return await self._run_sandboxed(genome, spec, item, output_spec, name, payload)

        executor = Executor(
            spec,
            provider=self.provider,
            tools=self.tools,
            model_policy={str(tier): name for tier, name in genome.model_policy.tiers.items()},
            deadline_ms=self.deadline_ms,
        )
        try:
            result = await asyncio.wait_for(
                executor.run(payload), timeout=self.deadline_ms / 1000.0 + 1.0
            )
        except Exception as exc:  # boundary: one item's failure is a row, not a crash
            return self._harness_error(item, type(exc).__name__)
        llm_ms = sum(span.latency_ms for span in result.trace if span.kind == "llm")
        spans = tuple(
            SpanRecord(
                node=span.node,
                kind=span.kind,
                status=span.status,
                latency_ms=span.latency_ms,
                tokens_in=span.tokens_in,
                tokens_out=span.tokens_out,
                cost_usd=span.cost_usd,
                error=span.error,
            )
            for span in result.trace
        )
        return self._grade(
            item,
            output_spec,
            result.output.get(name),
            latency_ms=result.metrics.latency_ms,
            planner_overhead_ms=max(0.0, result.metrics.latency_ms - llm_ms),
            cost_usd=result.metrics.cost_usd,
            tokens_in=result.metrics.tokens_in,
            tokens_out=result.metrics.tokens_out,
            spans=spans,
        )

    async def _run_sandboxed(
        self,
        genome: TopologyGenome,
        spec: GraphSpec,
        item: Item,
        output_spec: tuple[str, TopoType] | None,
        name: str,
        payload: Mapping[str, Any],
    ) -> ItemResult:
        """One item in a resource-limited child process (SPEC §5.7)."""
        job = job_for(
            spec,
            payload,
            model_policy={str(tier): value for tier, value in genome.model_policy.tiers.items()},
            deadline_ms=self.deadline_ms,
            provider_mode=self.provider.mode,
            track=self.track.track_id,
        )
        root = self.sandbox_root
        outcome = await asyncio.to_thread(
            run_in_sandbox,
            job,
            sandbox_dir=root / genome.genome_id / item.item_id,
            timeout_ms=self.deadline_ms + 1_000,
        )
        if outcome.status != "ok":
            return self._harness_error(item, outcome.status, detail=outcome.error)
        spans = tuple(
            SpanRecord(
                node=str(span.get("node", "")),
                kind=str(span.get("kind", "")),
                status=str(span.get("status", "")),
                latency_ms=float(span.get("latency_ms", 0.0)),
                tokens_in=int(span.get("tokens_in", 0)),
                tokens_out=int(span.get("tokens_out", 0)),
                cost_usd=float(span.get("cost_usd", 0.0)),
                error=None if span.get("error") is None else str(span["error"]),
            )
            for span in outcome.spans
        )
        llm_ms = sum(span.latency_ms for span in spans if span.kind == "llm")
        latency = float(outcome.metrics.get("latency_ms", outcome.wall_ms))
        return self._grade(
            item,
            output_spec,
            outcome.output.get(name),
            latency_ms=latency,
            planner_overhead_ms=max(0.0, latency - llm_ms),
            cost_usd=float(outcome.metrics.get("cost_usd", 0.0)),
            tokens_in=int(outcome.metrics.get("tokens_in", 0)),
            tokens_out=int(outcome.metrics.get("tokens_out", 0)),
            spans=spans,
        )

    def _harness_error(self, item: Item, error: str, *, detail: str | None = None) -> ItemResult:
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
            error=error if detail is None else f"{error}: {detail}",
        )

    def _grade(
        self,
        item: Item,
        output_spec: tuple[str, TopoType] | None,
        value: Any,
        *,
        latency_ms: float,
        planner_overhead_ms: float,
        cost_usd: float,
        tokens_in: int,
        tokens_out: int,
        spans: tuple[SpanRecord, ...],
    ) -> ItemResult:
        """Score one answer and assemble the row, whichever process produced it."""
        schema_violation = False
        if output_spec is not None and output_spec[1].kind != "any":
            schema_violation = not validate_instance(output_spec[1].to_json_schema(), value).ok
        mapping = value if isinstance(value, Mapping) else {}
        if self._record is not None:
            self._record[item.item_id] = dict(mapping)
        scored = self.track.score(item, mapping)
        passed = bool(scored.passed)
        return ItemResult(
            item_id=item.item_id,
            passed=passed,
            score=float(scored.score),
            latency_ms=latency_ms,
            planner_overhead_ms=planner_overhead_ms,
            cost_usd=cost_usd,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            schema_violation=schema_violation,
            status="ok",
            failure_class=(
                "unclassified"
                if passed
                else classify_for_track(
                    self.track, scored, item, mapping, schema_violation=schema_violation
                )
            ),
            # Only failures keep their spans: that is what reflective mutation reads, and a
            # passing item's trace is dead weight in the cache (SPEC §5.4).
            spans=() if passed else spans,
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
    "classify_for_track",
    "item_digest",
    "primary_output",
]
