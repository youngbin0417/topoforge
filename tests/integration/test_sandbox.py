"""Subprocess isolation: same answer, and a crash is a failed item (SPEC §5.7)."""

from __future__ import annotations

from pathlib import Path

import pytest

from topoforge.benchmarks.track_b.dataset import generate_dev
from topoforge.eval.runner import Evaluator
from topoforge.eval.simulated import SimulatedTriageProvider
from topoforge.evolution.tracks import setup_for
from topoforge.seeds import seed_by_name

pytestmark = pytest.mark.sandbox


def _evaluator(tmp_path: Path, *, sandbox: bool, deadline_ms: int = 4_000) -> Evaluator:
    setup = setup_for("b")
    return Evaluator(
        provider=SimulatedTriageProvider(),
        track=setup.track,
        sla=setup.sla,
        concurrency=1,
        deadline_ms=deadline_ms,
        tools=setup.registry(),
        sandbox=sandbox,
        sandbox_root=tmp_path / "sandbox",
    )


async def test_sandbox_matches_the_in_process_answer(tmp_path: Path) -> None:
    genome = seed_by_name("b", "seed:search")
    items = generate_dev(count=3)
    inside = await _evaluator(tmp_path / "in", sandbox=False).evaluate(genome, items)
    outside = await _evaluator(tmp_path / "out", sandbox=True).evaluate(genome, items)
    assert [row.passed for row in outside.items] == [row.passed for row in inside.items]
    assert outside.metrics.pass_rate == inside.metrics.pass_rate
    assert outside.metrics.n_items == 3


async def test_a_sandbox_death_is_a_failed_item_not_a_pass(tmp_path: Path) -> None:
    genome = seed_by_name("b", "seed:search")
    items = generate_dev(count=2)
    # 1 ms is below any run: the child fails, and the row must say so.
    result = await _evaluator(tmp_path, sandbox=True, deadline_ms=1).evaluate(genome, items)
    assert all(row.passed is False for row in result.items)
    assert all(row.status == "harness_error" for row in result.items)
    assert all(row.failure_class == "harness_error" for row in result.items)
    assert result.metrics.pass_rate == 0.0


def test_sandbox_refuses_a_provider_it_cannot_serialize(tmp_path: Path) -> None:
    from topoforge.eval.runner import _provider_mode

    setup = setup_for("b")

    class Realish:
        name = "realish"
        mode = "real"

        async def chat(self, req: object) -> object:  # pragma: no cover - never called
            raise AssertionError("unreachable")

        async def health(self) -> bool:
            return True

        async def aclose(self) -> None:
            return None

    with pytest.raises(Exception, match="serializable provider"):
        Evaluator(
            provider=Realish(),  # type: ignore[arg-type]  # reason: boundary probe
            track=setup.track,
            sla=setup.sla,
            sandbox=True,
            sandbox_root=tmp_path,
        )
    assert _provider_mode(Realish()) == "real"  # type: ignore[arg-type]
