"""Typed DAG execution over ``asyncio``: six node kinds, gating, loops, deadlines, metering.

The same executor runs inside the engine (through ``ir_bridge``) and inside every emitted
service (copied verbatim). It therefore imports only stdlib plus sibling runtime modules.

Semantics (SPEC §4.3, §7.3):

* ``llm`` — one provider call; ``output_schema`` is negotiated by the provider and judged by
  the verifier, never silently repaired.
* ``tool`` — registry lookup, per-attempt timeout, backoff retries; failure is ``ok=false``,
  not an exception that hides work.
* ``router`` — deterministic branch choice from ``Condition`` predicates. No LLM.
* ``verifier`` — rule evaluation with ``score`` = passed/total and ``ok`` at ``threshold``.
  ``on_fail="repair"`` makes one bounded repair call with the failing value and the rule
  messages, then re-evaluates the rules; the repaired value is never trusted unverified.
* ``fanout`` — broadcast/partition into ``out_i`` ports; branch variants travel with the value.
* ``join`` — vote/merge/first_ok/quorum with an ``agreement`` ratio. A merge/first_ok join
  fires as soon as one branch has arrived (the others were skipped by a router or never
  written), which is what makes ``entry → router → branch → merge`` graphs runnable; a vote
  or quorum join still needs at least two inputs, because a vote of one is not a vote.

A node whose inputs can never arrive is skipped, not failed. A run fails only when a declared
graph output cannot be produced, and then the original cause travels with the error.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .deadline import (
    BudgetExceeded,
    CycleGuardError,
    Deadline,
    DeadlineExceeded,
    NodeExecutionError,
)
from .provider import ChatRequest, Provider
from .spec import Condition, EdgeSpec, GraphSpec, NodeSpec, Variant, VerifierRule
from .tools import ToolRegistry, builtin_tools, call_with_retry
from .trace import Span, TraceCollector, digest
from .validate import validate_instance

Handler = Callable[["NodeContext", dict[str, Any]], Awaitable[dict[str, Any]]]
Status = str  # pending | done | skipped | error | timeout


@dataclass
class NodeContext:
    """Everything a handler may touch for one node execution."""

    graph: GraphSpec
    node: NodeSpec
    deadline: Deadline
    provider: Provider | None = None
    tools: ToolRegistry = field(default_factory=builtin_tools)
    model_policy: Mapping[str, str] = field(default_factory=dict)
    variant: Variant | None = None
    loop_iteration: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    provider_mode: str = "none"


@dataclass(frozen=True)
class RunMetrics:
    latency_ms: float
    cost_usd: float
    tokens_in: int
    tokens_out: int
    node_count: int
    loop_iterations: int
    provider_mode: str


@dataclass(frozen=True)
class RunResult:
    output: dict[str, Any]
    metrics: RunMetrics
    trace: tuple[Span, ...]
    failed_nodes: tuple[str, ...] = ()


@dataclass
class _Outcome:
    node: str
    status: Status
    outputs: dict[str, Any]
    span: Span
    variants: dict[str, Variant | None] = field(default_factory=dict)
    error: BaseException | None = None


def _resolve(payload: Any, path: str) -> tuple[bool, Any]:
    if not path:
        return True, payload
    current = payload
    for part in path.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, list):
            try:
                current = current[int(part)]
            except (ValueError, IndexError):
                return False, None
        else:
            return False, None
    return True, current


def evaluate_condition(condition: Condition, payload: Any) -> bool:
    """Decide one router predicate. Deterministic: no provider, no clock."""
    found, value = _resolve(payload, condition.field)
    op = condition.op
    if op == "exists":
        return found
    if not found:
        return False
    target = condition.value
    if op == "eq":
        return bool(value == target)
    if op == "ne":
        return bool(value != target)
    if op == "in":
        return isinstance(target, (list, tuple, set)) and value in target
    if op in ("lt", "lte", "gt", "gte"):
        try:
            if op == "lt":
                return bool(value < target)
            if op == "lte":
                return bool(value <= target)
            if op == "gt":
                return bool(value > target)
            return bool(value >= target)
        except TypeError:
            return False
    if op == "matches":
        return target is not None and re.search(str(target), str(value)) is not None
    raise NodeExecutionError(f"unknown router operator '{op}'")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _min_join_inputs(node: NodeSpec) -> int:
    """How many branches a join must see before it can run.

    ``merge``/``first_ok`` are one-of-N combinators: with a router in front, exactly one
    branch usually arrives and the others are skipped, so waiting for two would skip the join
    and lose the output. ``vote``/``quorum`` are agreements; running them on one branch would
    report ``agreement=1.0`` for a poll that never happened.
    """
    return 1 if node.mode in ("merge", "first_ok") else 2


def _deep_merge(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(left)
    for key, value in right.items():
        existing = merged.get(key)
        if isinstance(value, Mapping) and isinstance(existing, Mapping):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


class Executor:
    """Runs a ``GraphSpec`` once per call. Stateless between runs; safe to reuse."""

    def __init__(
        self,
        graph: GraphSpec,
        *,
        provider: Provider | None = None,
        tools: ToolRegistry | None = None,
        model_policy: Mapping[str, str] | None = None,
        handlers: Mapping[str, Handler] | None = None,
        deadline_ms: int = 30_000,
        clock: Callable[[], float] = time.perf_counter,
        cost_budget_usd: float | None = None,
    ) -> None:
        self.graph = graph
        self.provider = provider
        self.tools = builtin_tools() if tools is None else tools
        self.model_policy: Mapping[str, str] = dict(model_policy or {})
        self.deadline_ms = deadline_ms
        self.cost_budget_usd = cost_budget_usd
        self._clock = clock
        self._handlers: dict[str, Handler] = build_default_handlers()
        if handlers:
            self._handlers.update(handlers)
        self._nodes: dict[str, NodeSpec] = {node.id: node for node in graph.nodes}
        self._outgoing: dict[str, tuple[EdgeSpec, ...]] = {
            node_id: tuple(edge for edge in graph.edges if edge.src[0] == node_id)
            for node_id in self._nodes
        }
        self._sccs = _strongly_connected(graph)
        self._scc_of: dict[str, int] = {
            node_id: index for index, members in enumerate(self._sccs) for node_id in members
        }

    # ------------------------------------------------------------------ public

    async def run(self, payload: Mapping[str, Any]) -> RunResult:
        started = self._clock()
        deadline = Deadline(self.deadline_ms, clock=self._clock)
        trace = TraceCollector()
        values: dict[tuple[str, str], Any] = {}
        skipped: set[tuple[str, str]] = set()
        status: dict[str, Status] = {node_id: "pending" for node_id in self._nodes}
        variants: dict[tuple[str, str], Variant | None] = {}
        errors: dict[str, BaseException] = {}
        loop_counts: dict[str, int] = {}
        loop_iterations = 0

        if not self._nodes:
            raise NodeExecutionError("graph has no nodes")
        entry = self._nodes[self.graph.entry]
        for port in entry.inputs:
            values[(entry.id, port)] = payload.get(port)

        while True:
            self._propagate_skips(status, skipped, values)
            pending = [node_id for node_id in self._nodes if status[node_id] == "pending"]
            if not pending:
                break
            if deadline.expired():
                raise DeadlineExceeded(f"run exceeded {self.deadline_ms} ms")
            ready = [node_id for node_id in pending if self._can_start(node_id, values, skipped)]
            if not ready:
                blocked = ", ".join(sorted(pending))
                raise NodeExecutionError(f"graph is blocked; no node can start: {blocked}")
            outcomes = await self._run_ready(ready, deadline, trace, values, variants, loop_counts)
            for outcome in outcomes:
                if outcome.error is not None:
                    errors[outcome.node] = outcome.error
                    status[outcome.node] = outcome.status
                    for port in self._nodes[outcome.node].outputs_ports():
                        skipped.add((outcome.node, port))
                else:
                    status[outcome.node] = "done"
                    for port, value in outcome.outputs.items():
                        values[(outcome.node, port)] = value
                        if self._nodes[outcome.node].kind == "fanout":
                            variants[(outcome.node, port)] = outcome.variants.get(port)
                loop_iterations += self._fire_edges(
                    outcome, values, skipped, status, variants, errors, loop_counts
                )

        output: dict[str, Any] = {}
        missing: list[str] = []
        for name, node_id, port in self.graph.outputs:
            if (node_id, port) in values and (node_id, port) not in skipped:
                output[name] = values[(node_id, port)]
            else:
                missing.append(name)
        if missing:
            raise self._missing_output_error(missing, errors)

        spans = tuple(trace.spans)
        cost = sum(span.cost_usd for span in spans)
        if self.cost_budget_usd is not None and cost > self.cost_budget_usd:
            raise BudgetExceeded(f"run cost ${cost:.6f} exceeds ${self.cost_budget_usd:.6f}")
        modes = {span.provider_mode for span in spans if span.provider_mode != "none"}
        metrics = RunMetrics(
            latency_ms=(self._clock() - started) * 1000.0,
            cost_usd=cost,
            tokens_in=sum(span.tokens_in for span in spans),
            tokens_out=sum(span.tokens_out for span in spans),
            node_count=len(spans),
            loop_iterations=loop_iterations,
            provider_mode=",".join(sorted(modes)) if modes else "none",
        )
        return RunResult(output=output, metrics=metrics, trace=spans, failed_nodes=tuple(errors))

    # ----------------------------------------------------------- scheduling

    def _propagate_skips(
        self,
        status: dict[str, Status],
        skipped: set[tuple[str, str]],
        values: dict[tuple[str, str], Any],
    ) -> None:
        changed = True
        while changed:
            changed = False
            for node_id, node in self._nodes.items():
                if status[node_id] != "pending" or node_id == self.graph.entry:
                    continue
                resolved = 0
                available = 0
                for port in node.inputs:
                    key = (node_id, port)
                    if key in values:
                        resolved += 1
                        available += 1
                    elif key in skipped:
                        resolved += 1
                if resolved < len(node.inputs):
                    continue
                if available == len(node.inputs):
                    continue
                if node.kind == "join" and available >= _min_join_inputs(node):
                    continue
                status[node_id] = "skipped"
                changed = True
                for edge in self._outgoing.get(node_id, ()):
                    skipped.add(edge.dst)

    def _can_start(
        self,
        node_id: str,
        values: dict[tuple[str, str], Any],
        skipped: set[tuple[str, str]],
    ) -> bool:
        node = self._nodes[node_id]
        if node_id == self.graph.entry:
            return all((node_id, port) in values for port in node.inputs)
        available = 0
        for port in node.inputs:
            key = (node_id, port)
            if key in values:
                available += 1
            elif key not in skipped:
                return False
        if node.kind == "join":
            return available >= _min_join_inputs(node)
        return available == len(node.inputs)

    async def _run_ready(
        self,
        ready: list[str],
        deadline: Deadline,
        trace: TraceCollector,
        values: dict[tuple[str, str], Any],
        variants: dict[tuple[str, str], Variant | None],
        loop_counts: Mapping[str, int],
    ) -> list[_Outcome]:
        tasks: list[asyncio.Task[_Outcome]] = []
        async with asyncio.TaskGroup() as group:
            for node_id in ready:
                node = self._nodes[node_id]
                inputs = {
                    port: values[(node_id, port)]
                    for port in node.inputs
                    if (node_id, port) in values
                }
                tasks.append(
                    group.create_task(
                        self._run_node(
                            node,
                            inputs,
                            deadline,
                            self._variant_for(node_id, variants),
                            loop_counts.get(node_id, 0),
                        )
                    )
                )
        outcomes = [task.result() for task in tasks]
        for outcome in outcomes:
            trace.record(outcome.span)
        return outcomes

    def _variant_for(
        self,
        node_id: str,
        variants: dict[tuple[str, str], Variant | None],
    ) -> Variant | None:
        for port in self._nodes[node_id].inputs:
            variant = variants.get((node_id, port))
            if variant is not None:
                return variant
            for edge in self.graph.edges:
                if edge.dst == (node_id, port) and edge.src in variants:
                    inherited = variants[edge.src]
                    if inherited is not None:
                        variants[(node_id, port)] = inherited
                        return inherited
        return None

    async def _run_node(
        self,
        node: NodeSpec,
        inputs: dict[str, Any],
        deadline: Deadline,
        variant: Variant | None,
        loop_iteration: int,
    ) -> _Outcome:
        started = self._clock()
        context = NodeContext(
            graph=self.graph,
            node=node,
            deadline=deadline,
            provider=self.provider,
            tools=self.tools,
            model_policy=self.model_policy,
            variant=variant,
            loop_iteration=loop_iteration,
        )
        outputs: dict[str, Any] = {}
        produced_variants: dict[str, Variant | None] = {}
        status: Status = "ok"
        error: BaseException | None = None
        budget_ms = deadline.budget_ms(node.timeout_ms)
        try:
            if node.kind == "fanout":
                outputs, produced_variants = _fanout_outputs(node, inputs)
            else:
                handler = self._handlers.get(node.kind)
                if handler is None:
                    raise NodeExecutionError(f"no handler for node kind '{node.kind}'")
                outputs = await asyncio.wait_for(
                    handler(context, inputs), timeout=max(budget_ms / 1000.0, 0.001)
                )
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            status = "timeout"
            error = DeadlineExceeded(f"node '{node.id}' exceeded {budget_ms:.0f} ms")
        except Exception as exc:
            # Boundary: every node failure becomes a span; the run decides from the trace.
            status = "error"
            error = exc
        span = Span(
            node=node.id,
            kind=node.kind,
            status=status,
            latency_ms=(self._clock() - started) * 1000.0,
            tokens_in=context.tokens_in,
            tokens_out=context.tokens_out,
            cost_usd=context.cost_usd,
            output_digest=digest(outputs) if status == "ok" else None,
            error=None if error is None else f"{type(error).__name__}: {error}",
            loop_iteration=loop_iteration,
            provider_mode=context.provider_mode,
        )
        return _Outcome(
            node=node.id,
            status=status,
            outputs=outputs,
            span=span,
            variants=produced_variants,
            error=error,
        )

    def _fire_edges(
        self,
        outcome: _Outcome,
        values: dict[tuple[str, str], Any],
        skipped: set[tuple[str, str]],
        status: dict[str, Status],
        variants: dict[tuple[str, str], Variant | None],
        errors: dict[str, BaseException],
        loop_counts: dict[str, int],
    ) -> int:
        loops = 0
        node = self._nodes[outcome.node]
        route: Any = outcome.outputs.get("route")
        terminal = False
        if node.kind == "router" and isinstance(route, str):
            terminal = any(
                branch.branch_id == route and branch.terminal for branch in node.branches
            )
        for edge in self._outgoing.get(outcome.node, ()):
            if edge.when is not None:
                if node.kind != "router":
                    raise NodeExecutionError(
                        f"edge {edge.src}->{edge.dst} is gated but its source is not a router"
                    )
                if route != edge.when or terminal:
                    skipped.add(edge.dst)
                    continue
            if edge.loop_back:
                loops += self._loop_back(
                    edge, values, skipped, status, variants, errors, loop_counts
                )
                continue
            if outcome.error is not None or edge.src in skipped:
                skipped.add(edge.dst)
                continue
            values[edge.dst] = values.get(edge.src)
            if edge.src in variants:
                variants[edge.dst] = variants[edge.src]
        return loops

    def _loop_back(
        self,
        edge: EdgeSpec,
        values: dict[tuple[str, str], Any],
        skipped: set[tuple[str, str]],
        status: dict[str, Status],
        variants: dict[tuple[str, str], Variant | None],
        errors: dict[str, BaseException],
        loop_counts: dict[str, int],
    ) -> int:
        head = edge.src[0]
        limit = self.graph.max_loop_iterations
        if limit < 1:
            raise CycleGuardError(f"edge {edge.src}->{edge.dst} loops but max_loop_iterations is 0")
        if loop_counts.get(head, 0) >= limit:
            raise CycleGuardError(f"loop through '{head}' exceeded {limit} iteration(s)")
        loop_counts[head] = loop_counts.get(head, 0) + 1
        carried = values.get(edge.src)
        members = set(self._sccs[self._scc_of[head]])
        for node_id in members:
            status[node_id] = "pending"
            for port in self._nodes[node_id].outputs_ports():
                values.pop((node_id, port), None)
                skipped.discard((node_id, port))
                variants.pop((node_id, port), None)
            errors.pop(node_id, None)
        # Inputs written by edges inside the loop must be re-derived on the next pass; only
        # the loop-carried value survives, otherwise stale inputs re-run the body forever.
        for internal in self.graph.edges:
            if internal.dst[0] in members and internal.src[0] in members and not internal.loop_back:
                values.pop(internal.dst, None)
                skipped.discard(internal.dst)
        values[edge.dst] = carried
        skipped.discard(edge.dst)
        return 1

    def _missing_output_error(
        self, missing: list[str], errors: Mapping[str, BaseException]
    ) -> BaseException:
        for error in errors.values():
            if isinstance(error, CycleGuardError):
                return error
        for error in errors.values():
            if isinstance(error, DeadlineExceeded):
                return error
        failed = ", ".join(f"{node_id}({type(err).__name__})" for node_id, err in errors.items())
        detail = f"; failed nodes: {failed}" if failed else ""
        return NodeExecutionError(f"graph output(s) {missing} were not produced{detail}")


def _fanout_outputs(
    node: NodeSpec, inputs: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Variant | None]]:
    payload = inputs.get("in")
    count = max(2, node.branches_count)
    if node.strategy == "partition" and isinstance(payload, list):
        size = max(1, math.ceil(len(payload) / count))
        chunks: list[Any] = [payload[index * size : (index + 1) * size] for index in range(count)]
    else:
        chunks = [payload] * count
    outputs = {f"out_{index}": chunks[index] for index in range(count)}
    variants: dict[str, Variant | None] = {
        f"out_{index}": node.variants[index] if index < len(node.variants) else None
        for index in range(count)
    }
    return outputs, variants


def _strongly_connected(graph: GraphSpec) -> list[list[str]]:
    """Tarjan SCC (recursive; graphs are capped at 12 nodes). Single self-loops count."""
    outgoing: dict[str, list[str]] = {node.id: [] for node in graph.nodes}
    for edge in graph.edges:
        if edge.src[0] in outgoing:
            outgoing[edge.src[0]].append(edge.dst[0])

    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []
    counter = [0]

    def strongconnect(node_id: str) -> None:
        index[node_id] = low[node_id] = counter[0]
        counter[0] += 1
        stack.append(node_id)
        on_stack.add(node_id)
        for target in outgoing.get(node_id, []):
            if target not in outgoing:
                continue
            if target not in index:
                strongconnect(target)
                low[node_id] = min(low[node_id], low[target])
            elif target in on_stack:
                low[node_id] = min(low[node_id], index[target])
        if low[node_id] == index[node_id]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node_id:
                    break
            components.append(sorted(component))

    for node in graph.nodes:
        if node.id not in index:
            strongconnect(node.id)
    return components


# --------------------------------------------------------------------- handlers


def _render_user_input(inputs: Mapping[str, Any]) -> str:
    if len(inputs) == 1 and isinstance(inputs.get("context"), str):
        return str(inputs["context"])
    return json.dumps({key: value for key, value in inputs.items()}, ensure_ascii=False)


async def _llm_handler(context: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
    node = context.node
    policy = context.model_policy
    model = node.model_override or policy.get(node.tier)
    if not model:
        raise NodeExecutionError(f"no model configured for tier '{node.tier}'")
    temperature = node.temperature
    prompt = node.system_prompt
    if context.variant is not None:
        temperature = min(2.0, max(0.0, temperature + context.variant.temperature_delta))
        if context.variant.prompt_suffix:
            prompt = f"{prompt}\n{context.variant.prompt_suffix}"
        if context.variant.tier_override:
            model = policy.get(context.variant.tier_override, model)
    provider = context.provider
    if provider is None:
        raise NodeExecutionError(f"llm node '{node.id}' needs a provider")
    response = await provider.chat(
        ChatRequest(
            model=model,
            system=prompt,
            user=_render_user_input(inputs),
            temperature=temperature,
            max_output_tokens=node.max_output_tokens,
            response_schema=node.output_schema,
            response_schema_name=node.id,
        )
    )
    context.tokens_in += response.tokens_in
    context.tokens_out += response.tokens_out
    context.cost_usd += response.cost_usd
    context.provider_mode = response.provider_mode
    return {"text": response.text, "data": response.data}


async def _tool_handler(context: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
    node = context.node
    tool_name = node.tool_name or ""
    func = context.tools.get(tool_name)
    if func is None:
        raise NodeExecutionError(f"tool '{tool_name}' is not registered in this service")
    result, attempts, error = await call_with_retry(
        func,
        inputs.get("args", inputs),
        max_attempts=node.retry.max_attempts,
        backoff_ms=node.retry.backoff_ms,
        jitter=node.retry.jitter,
        deadline_ms=context.deadline.budget_ms(node.timeout_ms),
    )
    if error is not None:
        return {"result": {"error": type(error).__name__, "attempts": attempts}, "ok": False}
    return {"result": result, "ok": True}


async def _router_handler(context: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
    node = context.node
    payload = inputs.get("in")
    route = node.default_branch
    for branch in node.branches:
        if evaluate_condition(branch.when, payload):
            route = branch.branch_id
            break
    return {"value": payload, "route": route}


async def _verifier_handler(context: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
    node = context.node
    value = inputs.get("in")
    issues, score = await _score_rules(context, node, value)
    ok = bool(node.rules) and score >= node.threshold
    if not ok and node.on_fail == "repair":
        repaired_ok, candidate = await _repair_once(context, node, value, issues)
        if repaired_ok:
            repaired_issues, repaired_score = await _score_rules(context, node, candidate)
            if repaired_score >= node.threshold:
                return {
                    "value": candidate,
                    "ok": True,
                    "score": repaired_score,
                    "issues": [*repaired_issues, "repaired: one bounded repair attempt"],
                }
            issues = [*repaired_issues, "repair attempt did not satisfy the rules"]
            score = repaired_score
            value = candidate
    if not ok and node.on_fail == "fallback":
        issues.append("on_fail=fallback is not implemented; value passed through unmodified")
    return {"value": value, "ok": ok, "score": score, "issues": issues}


async def _score_rules(context: NodeContext, node: NodeSpec, value: Any) -> tuple[list[str], float]:
    """Run every rule over one value: ``(issues, passed/total)``."""
    issues: list[str] = []
    earned = 0.0
    total = 0
    for rule in node.rules:
        total += 1
        ok, message, partial = await _apply_rule(context, rule, value)
        if ok:
            earned += 1.0 if partial is None else partial
        else:
            issues.append(f"{rule.rule_id}: {message}")
    return issues, (earned / total if total else 0.0)


_REPAIR_SYSTEM = (
    "You repair a JSON answer that failed validation. Return only the corrected JSON value "
    "that satisfies the schema. Do not invent values that were not in the answer you were "
    "given: when a field cannot be recovered from it, omit the field instead of guessing."
)


async def _repair_once(
    context: NodeContext, node: NodeSpec, value: Any, issues: Sequence[str]
) -> tuple[bool, Any]:
    """One bounded repair call for ``on_fail="repair"`` (SPEC §5.4 R-3, Phase 3).

    The verifier holds the failing value and the rule messages, not the upstream document, so
    the repair pass may only reshape what it was given. That keeps the extra call cheap and
    keeps a repair from inventing evidence: fields it cannot fix are dropped, and the second
    rule evaluation still decides the outcome.
    """
    provider = context.provider
    if provider is None:
        return False, value
    model = (
        node.model_override
        or context.model_policy.get(node.tier)
        or next(iter(context.model_policy.values()), "")
    )
    if not model:
        return False, value
    response = await provider.chat(
        ChatRequest(
            model=model,
            system=_REPAIR_SYSTEM,
            user=json.dumps({"value": value, "issues": issues}, ensure_ascii=False, default=str),
            response_schema=node.target_type,
            response_schema_name=f"{node.id}.repair",
        )
    )
    context.tokens_in += response.tokens_in
    context.tokens_out += response.tokens_out
    context.cost_usd += response.cost_usd
    context.provider_mode = response.provider_mode
    data = response.data
    if data is None:
        try:
            data = json.loads(response.text)
        except json.JSONDecodeError:
            return False, value
    return True, data


async def _apply_rule(
    context: NodeContext, rule: VerifierRule, value: Any
) -> tuple[bool, str, float | None]:
    if rule.kind == "json_schema":
        outcome = validate_instance(rule.json_schema, value)
        return outcome.ok, "; ".join(outcome.errors), None
    if rule.kind == "regex":
        found, subject = _resolve(value, rule.field)
        if not found or rule.pattern is None:
            return False, f"field '{rule.field}' not found", None
        return re.search(rule.pattern, str(subject)) is not None, "pattern did not match", None
    if rule.kind == "required_fields":
        found, subject = _resolve(value, rule.field)
        if not found or not isinstance(subject, Mapping):
            return False, f"field '{rule.field}' is not an object", None
        missing = [name for name in rule.allowed if name not in subject]
        return not missing, f"missing fields {missing}", None
    if rule.kind == "numeric_range":
        found, subject = _resolve(value, rule.field)
        if not found or not isinstance(subject, (int, float)) or isinstance(subject, bool):
            return False, f"field '{rule.field}' is not numeric", None
        if rule.minimum is not None and subject < rule.minimum:
            return False, f"{subject} < minimum {rule.minimum}", None
        if rule.maximum is not None and subject > rule.maximum:
            return False, f"{subject} > maximum {rule.maximum}", None
        return True, "", None
    if rule.kind == "enum_membership":
        found, subject = _resolve(value, rule.field)
        if not found:
            return False, f"field '{rule.field}' not found", None
        return str(subject) in rule.allowed, f"{subject!r} not in {rule.allowed}", None
    if rule.kind == "rubric_llm":
        provider = context.provider
        if provider is None:
            return False, "rubric_llm needs a provider", None
        rubric = rule.rubric or "Judge whether the value satisfies the requirement."
        response = await provider.chat(
            ChatRequest(
                model=context.model_policy.get(rule.tier, ""),
                system=f'{rubric}\nReturn JSON: {{"score": <0..1>, "reason": "..."}}',
                user=json.dumps(value, ensure_ascii=False, default=str),
                response_schema={
                    "type": "object",
                    "properties": {
                        "score": {"type": "number"},
                        "reason": {"type": "string"},
                    },
                    "required": ["score"],
                    "additionalProperties": False,
                },
                response_schema_name=rule.rule_id,
            )
        )
        context.tokens_in += response.tokens_in
        context.tokens_out += response.tokens_out
        context.cost_usd += response.cost_usd
        context.provider_mode = response.provider_mode
        data = response.data if isinstance(response.data, Mapping) else {}
        raw_score = data.get("score", 0.0)
        score = float(raw_score) if isinstance(raw_score, int | float) else 0.0
        score = min(1.0, max(0.0, score))
        return score >= 0.5, str(data.get("reason", "rubric score below 0.5")), score
    raise NodeExecutionError(f"unknown verifier rule kind '{rule.kind}'")


async def _join_handler(context: NodeContext, inputs: dict[str, Any]) -> dict[str, Any]:
    node = context.node
    items = [inputs[f"in_{index}"] for index in range(node.arity) if f"in_{index}" in inputs]
    if not items:
        raise NodeExecutionError(f"join '{node.id}' received no inputs")
    keys = [_canonical(item) for item in items]
    counts = Counter(keys)
    best_key, best_count = max(counts.items(), key=lambda pair: (pair[1], -keys.index(pair[0])))
    agreement = best_count / len(items)
    if node.mode in ("vote", "quorum"):
        winner = next(item for item, key in zip(items, keys, strict=True) if key == best_key)
        if node.mode == "quorum" and node.quorum is not None and best_count < node.quorum:
            return {"out": None, "agreement": agreement}
        return {"out": winner, "agreement": agreement}
    if node.mode == "merge":
        if all(isinstance(item, Mapping) for item in items):
            merged: dict[str, Any] = {}
            for item in items:
                merged = _deep_merge(merged, item)
            return {"out": merged, "agreement": agreement}
        return {"out": items[0], "agreement": 1.0 / len(items)}
    if node.mode == "first_ok":
        for item in items:
            if item is None:
                continue
            if isinstance(item, Mapping) and item.get("ok") is False:
                continue
            return {"out": item, "agreement": 1.0}
        return {"out": items[0], "agreement": 0.0}
    raise NodeExecutionError(f"unknown join mode '{node.mode}'")


def build_default_handlers() -> dict[str, Handler]:
    """The handler set for the five non-structural kinds (fanout runs in the scheduler)."""
    return {
        "llm": _llm_handler,
        "tool": _tool_handler,
        "router": _router_handler,
        "verifier": _verifier_handler,
        "join": _join_handler,
    }


__all__ = [
    "Executor",
    "Handler",
    "NodeContext",
    "RunMetrics",
    "RunResult",
    "build_default_handlers",
    "evaluate_condition",
]
