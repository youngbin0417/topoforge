"""Executor semantics: six node kinds, gating, loops, deadlines, metering (SPEC §4.3)."""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.unit.runtime import helpers as h
from topoforge.runtime.deadline import (
    CycleGuardError,
    DeadlineExceeded,
    NodeExecutionError,
)
from topoforge.runtime.executor import Executor, evaluate_condition
from topoforge.runtime.provider import ChatRequest, ChatResponse, FixtureProvider
from topoforge.runtime.spec import Condition, VerifierRule


class CapturingProvider(FixtureProvider):
    def __init__(self, *, delay: float = 0.0, replies: list[dict[str, object]] | None = None):
        super().__init__()
        self.requests: list[ChatRequest] = []
        self.delay = delay
        self.replies = replies or []

    async def chat(self, req: ChatRequest) -> ChatResponse:
        self.requests.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        data = self.replies.pop(0) if self.replies else {"answer": "ok"}
        if req.response_schema is None:
            data = None
        return ChatResponse(
            text=json.dumps(data) if data is not None else "text-only",
            data=data,
            tokens_in=10,
            tokens_out=5,
            provider_mode="fixture",
        )


def _one_llm(prompt: str = "x") -> object:
    return h.graph(
        [h.llm("ask", system_prompt=prompt)],
        [],
        entry="ask",
        outputs={"final": "ask.data"},
    )


async def test_executor_runs_verified_shape_and_traces() -> None:
    spec = h.graph(
        [
            h.llm("ask"),
            h.verifier(
                "check",
                rules=(VerifierRule(rule_id="s", kind="json_schema", json_schema=h.ANSWER_SCHEMA),),
            ),
        ],
        [h.edge("ask.data", "check.in")],
        entry="ask",
        outputs={"final": "check.value", "ok": "check.ok"},
    )
    result = await Executor(
        spec, provider=CapturingProvider(), model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"context": "hello"})

    assert result.output["final"] == {"answer": "ok"}
    assert result.output["ok"] is True
    assert result.metrics.provider_mode == "fixture"
    assert result.metrics.node_count == 2
    assert [span.node for span in result.trace] == ["ask", "check"]
    assert result.trace[0].output_digest is not None
    assert "hello" not in (result.trace[0].output_digest or "")


async def test_executor_router_selects_matching_branch_and_skips_other() -> None:
    spec = h.graph(
        [
            h.router(
                "route",
                branches=(
                    h.branch("cheap", field="tier", op="eq", value="free"),
                    h.branch("full", field="tier", op="eq", value="paid"),
                ),
                default="full",
            ),
            h.llm("small_path", inputs=("context",), tier="nano"),
            h.llm("large_path", inputs=("context",), tier="large"),
        ],
        [
            h.edge("route.value", "small_path.context", when="cheap"),
            h.edge("route.value", "large_path.context", when="full"),
        ],
        entry="route",
        outputs={"small": "small_path.text"},
    )

    class _P(CapturingProvider):
        pass

    result = await Executor(
        spec,
        provider=_P(),
        model_policy={"small": "m", "nano": "n", "large": "l"},
        deadline_ms=5_000,
    ).run({"in": {"tier": "free"}})

    assert result.output["small"] == '{"answer": "ok"}'
    assert [span.node for span in result.trace] == ["route", "small_path"]


async def test_executor_terminal_router_branch_stops_downstream() -> None:
    spec = h.graph(
        [
            h.router(
                "guard",
                branches=(
                    h.branch("blocked", field="blocked", op="eq", value=True, terminal=True),
                    h.branch("allowed", field="blocked", op="eq", value=False),
                ),
                default="allowed",
            ),
            h.llm("work", inputs=("context",)),
        ],
        [
            h.edge("guard.value", "work.context", when="allowed"),
        ],
        entry="guard",
        outputs={"out": "guard.value"},
        max_loop_iterations=0,
    )
    result = await Executor(
        spec, provider=CapturingProvider(), model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {"blocked": True}})
    assert result.output["out"] == {"blocked": True}
    assert [span.node for span in result.trace] == ["guard"]


async def test_executor_fanout_runs_consumers_concurrently() -> None:
    spec = h.graph(
        [
            h.fanout("split", branches=3),
            h.llm("a"),
            h.llm("b"),
            h.llm("c"),
            h.join("vote", arity=3, mode="vote"),
        ],
        [
            h.edge("split.out_0", "a.context"),
            h.edge("split.out_1", "b.context"),
            h.edge("split.out_2", "c.context"),
            h.edge("a.data", "vote.in_0"),
            h.edge("b.data", "vote.in_1"),
            h.edge("c.data", "vote.in_2"),
        ],
        entry="split",
        outputs={"final": "vote.out", "agreement": "vote.agreement"},
    )
    started = asyncio.get_running_loop().time()
    result = await Executor(
        spec, provider=CapturingProvider(delay=0.05), model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {"question": "why"}})
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < 0.12, f"consumers did not run concurrently: {elapsed:.3f}s"
    assert result.output["final"] == {"answer": "ok"}
    assert result.output["agreement"] == pytest.approx(1.0)


async def test_executor_join_vote_reports_disagreement() -> None:
    spec = h.graph(
        [
            h.fanout("split", branches=3),
            h.llm("a"),
            h.llm("b"),
            h.llm("c"),
            h.join("vote", arity=3, mode="vote"),
        ],
        [
            h.edge("split.out_0", "a.context"),
            h.edge("split.out_1", "b.context"),
            h.edge("split.out_2", "c.context"),
            h.edge("a.data", "vote.in_0"),
            h.edge("b.data", "vote.in_1"),
            h.edge("c.data", "vote.in_2"),
        ],
        entry="split",
        outputs={"final": "vote.out", "agreement": "vote.agreement"},
    )
    provider = CapturingProvider(replies=[{"answer": "x"}, {"answer": "x"}, {"answer": "y"}])
    result = await Executor(
        spec, provider=provider, model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {}})
    assert result.output["final"] == {"answer": "x"}
    assert result.output["agreement"] == pytest.approx(2 / 3)


async def test_executor_join_quorum_below_threshold_returns_none() -> None:
    spec = h.graph(
        [
            h.fanout("split", branches=3),
            h.llm("a"),
            h.llm("b"),
            h.llm("c"),
            h.join("quorum", arity=3, mode="quorum", quorum=3),
        ],
        [
            h.edge("split.out_0", "a.context"),
            h.edge("split.out_1", "b.context"),
            h.edge("split.out_2", "c.context"),
            h.edge("a.data", "quorum.in_0"),
            h.edge("b.data", "quorum.in_1"),
            h.edge("c.data", "quorum.in_2"),
        ],
        entry="split",
        outputs={"final": "quorum.out"},
    )
    provider = CapturingProvider(replies=[{"answer": "x"}, {"answer": "x"}, {"answer": "y"}])
    result = await Executor(
        spec, provider=provider, model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {}})
    assert result.output["final"] is None


async def test_executor_join_merge_deep_merges_mappings() -> None:
    spec = h.graph(
        [
            h.fanout("split", branches=2),
            h.llm("a"),
            h.llm("b"),
            h.join("merge", arity=2, mode="merge"),
        ],
        [
            h.edge("split.out_0", "a.context"),
            h.edge("split.out_1", "b.context"),
            h.edge("a.data", "merge.in_0"),
            h.edge("b.data", "merge.in_1"),
        ],
        entry="split",
        outputs={"final": "merge.out"},
    )
    provider = CapturingProvider(
        replies=[{"answer": "a", "meta": {"x": 1}}, {"answer": "a", "meta": {"x": 1}}]
    )
    result = await Executor(
        spec, provider=provider, model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {}})
    assert result.output["final"] == {"answer": "a", "meta": {"x": 1}}


async def test_executor_join_first_ok_skips_failed_branch_value() -> None:
    spec = h.graph(
        [
            h.fanout("split", branches=2),
            h.llm("a"),
            h.llm("b"),
            h.join("pick", arity=2, mode="first_ok"),
        ],
        [
            h.edge("split.out_0", "a.context"),
            h.edge("split.out_1", "b.context"),
            h.edge("a.data", "pick.in_0"),
            h.edge("b.data", "pick.in_1"),
        ],
        entry="split",
        outputs={"final": "pick.out"},
    )
    provider = CapturingProvider(replies=[{"ok": False, "answer": "bad"}, {"answer": "good"}])
    result = await Executor(
        spec, provider=provider, model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {}})
    assert result.output["final"] == {"answer": "good"}


async def test_executor_deadline_cancels_run() -> None:
    spec = _one_llm()
    executor = Executor(
        spec, provider=CapturingProvider(delay=0.3), model_policy={"small": "m"}, deadline_ms=80
    )
    with pytest.raises(DeadlineExceeded):
        await executor.run({"context": "x"})


async def test_executor_node_timeout_surfaces_as_deadline_error() -> None:
    spec = h.graph(
        [h.llm("ask", timeout_ms=50)],
        [],
        entry="ask",
        outputs={"final": "ask.data"},
    )
    executor = Executor(
        spec, provider=CapturingProvider(delay=0.3), model_policy={"small": "m"}, deadline_ms=5_000
    )
    with pytest.raises(DeadlineExceeded):
        await executor.run({"context": "x"})


async def test_executor_cycle_without_iterations_is_rejected() -> None:
    spec = h.graph(
        [
            h.router(
                "loop_head",
                branches=(
                    h.branch("again", field="more", op="eq", value=True),
                    h.branch("done", field="more", op="eq", value=False),
                ),
                default="done",
                is_loop_head=True,
            ),
            h.llm("body", inputs=("context",)),
        ],
        [
            h.edge("loop_head.value", "body.context", when="again"),
            h.edge("body.data", "loop_head.in", loop_back=True),
        ],
        entry="loop_head",
        outputs={"out": "loop_head.value", "body": "body.text"},
        max_loop_iterations=0,
    )
    with pytest.raises(CycleGuardError):
        await Executor(
            spec, provider=CapturingProvider(), model_policy={"small": "m"}, deadline_ms=5_000
        ).run({"in": {"more": True}})


async def test_executor_loop_runs_until_router_chooses_exit() -> None:
    spec = h.graph(
        [
            h.router(
                "loop_head",
                branches=(
                    h.branch("again", field="more", op="eq", value=True),
                    h.branch("done", field="more", op="eq", value=False),
                ),
                default="done",
                is_loop_head=True,
            ),
            h.llm("body", inputs=("context",)),
        ],
        [
            h.edge("loop_head.value", "body.context", when="again"),
            h.edge("body.data", "loop_head.in", loop_back=True),
        ],
        entry="loop_head",
        outputs={"out": "loop_head.value"},
        max_loop_iterations=1,
    )
    result = await Executor(
        spec, provider=CapturingProvider(), model_policy={"small": "m"}, deadline_ms=5_000
    ).run({"in": {"more": True}})
    # Router saw `True` twice: the loop body re-entered the head, then the head's input was
    # the body's answer dict, where `more` is absent, so the default branch ends the loop.
    assert result.output["out"] == {"answer": "ok"}
    assert result.metrics.loop_iterations == 1


async def test_executor_tool_failure_is_ok_false_not_exception() -> None:
    async def broken(_: object) -> object:
        raise RuntimeError("tool exploded")

    from topoforge.runtime.tools import ToolRegistry

    registry = ToolRegistry({"explode": broken})
    spec = h.graph(
        [h.tool("run", name="explode")],
        [],
        entry="run",
        outputs={"ok": "run.ok", "result": "run.result"},
    )
    result = await Executor(spec, tools=registry, deadline_ms=5_000).run({"args": {}})
    assert result.output["ok"] is False
    assert result.output["result"]["attempts"] == 2  # type: ignore[index]


async def test_executor_tool_retry_succeeds_after_transient_failure() -> None:
    from topoforge.runtime.tools import ToolRegistry

    attempts = {"count": 0}

    async def flaky(_: object) -> dict[str, int]:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient")
        return {"ok": True}

    registry = ToolRegistry({"flaky": flaky})
    spec = h.graph(
        [h.tool("run", name="flaky")],
        [],
        entry="run",
        outputs={"ok": "run.ok", "result": "run.result"},
    )
    result = await Executor(spec, tools=registry, deadline_ms=5_000).run({"args": {}})
    assert result.output["ok"] is True
    assert result.output["result"] == {"ok": True}
    assert attempts["count"] == 2


async def test_executor_verifier_rules_cover_all_deterministic_kinds() -> None:
    spec = h.graph(
        [
            h.verifier(
                "check",
                rules=(
                    VerifierRule(rule_id="schema", kind="json_schema", json_schema=h.ANSWER_SCHEMA),
                    VerifierRule(rule_id="answer", kind="regex", field="answer", pattern="^ok"),
                    VerifierRule(rule_id="fields", kind="required_fields", allowed=("answer",)),
                ),
            )
        ],
        [],
        entry="check",
        outputs={"ok": "check.ok", "score": "check.score", "issues": "check.issues"},
    )
    result = await Executor(spec, deadline_ms=5_000).run({"in": {"answer": "ok then"}})
    assert result.output["ok"] is True
    assert result.output["score"] == pytest.approx(1.0)
    assert result.output["issues"] == []

    bad = await Executor(spec, deadline_ms=5_000).run({"in": {"answer": "nope"}})
    assert bad.output["ok"] is False
    assert bad.output["score"] == pytest.approx(2 / 3)
    assert any(issue.startswith("answer:") for issue in bad.output["issues"])


async def test_executor_numeric_range_and_enum_rules() -> None:
    rules = (
        VerifierRule(
            rule_id="total", kind="numeric_range", field="total", minimum=0.0, maximum=10.0
        ),
        VerifierRule(
            rule_id="kind", kind="enum_membership", field="currency", allowed=("KRW", "USD")
        ),
    )
    spec = h.graph(
        [h.verifier("check", rules=rules, threshold=0.5)],
        [],
        entry="check",
        outputs={"ok": "check.ok", "score": "check.score"},
    )
    good = await Executor(spec, deadline_ms=5_000).run({"in": {"total": 5, "currency": "KRW"}})
    assert good.output["ok"] is True
    bad = await Executor(spec, deadline_ms=5_000).run({"in": {"total": 11, "currency": "EUR"}})
    assert bad.output["ok"] is False
    assert bad.output["score"] == pytest.approx(0.0)


async def test_executor_verifier_repair_retries_once_and_keeps_the_repaired_value() -> None:
    """R-3 runtime half: a failing answer gets one bounded repair call, then the rules rerun."""
    spec = h.graph(
        [
            h.verifier(
                "check",
                rules=(VerifierRule(rule_id="s", kind="required_fields", allowed=("answer",)),),
                on_fail="repair",
            )
        ],
        [],
        entry="check",
        outputs={"value": "check.value", "ok": "check.ok", "issues": "check.issues"},
    )
    provider = CapturingProvider(replies=[{"answer": "fixed"}])
    result = await Executor(
        spec, provider=provider, deadline_ms=5_000, model_policy={"small": "gpt-4.1-mini"}
    ).run({"in": {}})
    assert result.output["ok"] is True
    assert result.output["value"] == {"answer": "fixed"}
    assert len(provider.requests) == 1
    assert any("repaired" in issue for issue in result.output["issues"])


async def test_executor_verifier_repair_without_a_provider_still_fails_the_item() -> None:
    spec = h.graph(
        [
            h.verifier(
                "check",
                rules=(VerifierRule(rule_id="s", kind="required_fields", allowed=("answer",)),),
                on_fail="repair",
            )
        ],
        [],
        entry="check",
        outputs={"ok": "check.ok", "issues": "check.issues"},
    )
    result = await Executor(spec, deadline_ms=5_000).run({"in": {}})
    assert result.output["ok"] is False
    assert any(issue.startswith("s:") for issue in result.output["issues"])


async def test_executor_verifier_repair_that_still_fails_is_not_a_pass() -> None:
    spec = h.graph(
        [
            h.verifier(
                "check",
                rules=(VerifierRule(rule_id="s", kind="required_fields", allowed=("answer",)),),
                on_fail="repair",
            )
        ],
        [],
        entry="check",
        outputs={"ok": "check.ok", "issues": "check.issues"},
    )
    provider = CapturingProvider(replies=[{"still": "wrong"}])
    result = await Executor(
        spec, provider=provider, deadline_ms=5_000, model_policy={"small": "gpt-4.1-mini"}
    ).run({"in": {}})
    assert result.output["ok"] is False
    assert any("did not satisfy" in issue for issue in result.output["issues"])


async def test_executor_fanout_variants_reach_downstream_llm() -> None:
    spec = h.graph(
        [
            h.fanout(
                "split",
                branches=2,
                variants=(h.variant("cold"), h.variant("hot", temperature_delta=0.7)),
            ),
            h.llm("cold_path"),
            h.llm("hot_path"),
        ],
        [
            h.edge("split.out_0", "cold_path.context"),
            h.edge("split.out_1", "hot_path.context"),
        ],
        entry="split",
        outputs={"cold": "cold_path.text", "hot": "hot_path.text"},
    )
    provider = CapturingProvider()
    await Executor(spec, provider=provider, model_policy={"small": "m"}, deadline_ms=5_000).run(
        {"in": {"q": 1}}
    )
    assert sorted(request.temperature for request in provider.requests) == [0.0, 0.7]


async def test_executor_provider_failure_marks_run_failed() -> None:
    class Failing(FixtureProvider):
        async def chat(self, req: ChatRequest) -> ChatResponse:
            raise RuntimeError("provider down")

    spec = _one_llm()
    executor = Executor(spec, provider=Failing(), model_policy={"small": "m"}, deadline_ms=5_000)
    with pytest.raises(NodeExecutionError) as excinfo:
        await executor.run({"context": "x"})
    assert "ask" in str(excinfo.value)


def test_evaluate_condition_operators() -> None:
    payload = {"a": {"b": 3}, "name": "invoice-001", "tags": ["x", "y"]}
    assert evaluate_condition(Condition(field="a.b", op="gte", value=3), payload)
    assert evaluate_condition(Condition(field="name", op="matches", value="^invoice"), payload)
    assert evaluate_condition(Condition(field="tags", op="in", value="x"), payload) is False
    assert evaluate_condition(Condition(field="tags.0", op="eq", value="x"), payload)
    assert evaluate_condition(Condition(field="missing", op="exists"), payload) is False
    assert evaluate_condition(Condition(field="a.b", op="lt", value="text"), payload) is False


# --- Phase 3: conditional branch merge --------------------------------------------------------


async def test_executor_merge_join_fires_on_one_arriving_branch() -> None:
    """A router that skips a branch must not lose the merge behind it (S-5, R-3)."""
    spec = h.graph(
        [
            h.router(
                "route",
                branches=(
                    h.branch("short", field="", op="matches", value=r"\A[0-9]+\Z"),
                    h.branch("long", field="", op="exists", value=None),
                ),
                default="long",
            ),
            h.llm("cheap"),
            h.llm("full"),
            h.join("merge", arity=2, mode="merge"),
        ],
        [
            h.edge("route.value", "cheap.context", when="short"),
            h.edge("route.value", "full.context", when="long"),
            h.edge("cheap.data", "merge.in_0"),
            h.edge("full.data", "merge.in_1"),
        ],
        entry="route",
        outputs={"final": "merge.out"},
    )
    result = await Executor(
        spec,
        provider=FixtureProvider(),
        deadline_ms=5_000,
        model_policy={"small": "gpt-4.1-mini"},
    ).run({"in": "12345"})
    statuses = {span.node: span.status for span in result.trace}
    assert statuses["cheap"] == "ok"
    assert "full" not in statuses  # skipped, never executed
    assert statuses["merge"] == "ok"
    assert result.output["final"] is not None


async def test_executor_vote_join_still_needs_two_branches() -> None:
    """A vote of one is not a vote: a one-branch vote join is skipped, not counted as agreement."""
    spec = h.graph(
        [
            h.router(
                "route",
                branches=(
                    h.branch("short", field="", op="matches", value=r"\A[0-9]+\Z"),
                    h.branch("long", field="", op="exists", value=None),
                ),
                default="long",
            ),
            h.llm("cheap"),
            h.llm("full"),
            h.join("vote", arity=2, mode="vote"),
        ],
        [
            h.edge("route.value", "cheap.context", when="short"),
            h.edge("route.value", "full.context", when="long"),
            h.edge("cheap.data", "vote.in_0"),
            h.edge("full.data", "vote.in_1"),
        ],
        entry="route",
        outputs={"final": "vote.out"},
    )
    with pytest.raises(NodeExecutionError):
        await Executor(
            spec,
            provider=FixtureProvider(),
            deadline_ms=5_000,
            model_policy={"small": "gpt-4.1-mini"},
        ).run({"in": "12345"})
