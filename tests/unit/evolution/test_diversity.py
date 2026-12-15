"""SPEC §5.6: a generation is probed for *behaviour* before ASHA spends budget on it.

The probe's job is to turn "18 structurally distinct candidates" into "one candidate per way of
answering". These tests pin the parts that make that a real narrowing rather than a random cut:
what a behaviour signature is, which member of a group represents it, the floor that keeps a
pool breedable, and the fact that an unmeasured candidate is kept rather than dropped.

The evaluator is a stub: the ranking the probe reads comes from the test's own outcome table, so
each test states the behaviour it is about instead of depending on a fixture's scoring.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from topoforge.benchmarks.common.protocol import Item
from topoforge.config import DiversitySection, RunConfig
from topoforge.eval.budget import BudgetGuard
from topoforge.eval.dataset import load_dataset
from topoforge.eval.metrics import FitnessWeights, SlaSpec
from topoforge.eval.results import ItemResult
from topoforge.eval.runner import EvaluationResult, aggregate
from topoforge.eval.scheduler import rung_subsets
from topoforge.evolution.diversity import (
    ProbeReport,
    answer_strength,
    behaviour_signature,
    probe_and_dedupe,
)
from topoforge.evolution.engine import _probe_slice
from topoforge.ir import LLMNode, TopologyGenome
from topoforge.mutator.base import rebuild, stamp
from topoforge.seeds import seed_naive, seed_verified

SLA = SlaSpec()
WEIGHTS = FitnessWeights()


def _items(count: int) -> list[Item]:
    return [Item(item_id=f"p{index:02d}", input={}, gold={}) for index in range(count)]


def _row(item_id: str, passed: bool, *, cost: float) -> ItemResult:
    return ItemResult(
        item_id=item_id,
        passed=passed,
        score=1.0 if passed else 0.0,
        latency_ms=1.0,
        planner_overhead_ms=0.0,
        cost_usd=cost,
        tokens_in=10,
        tokens_out=5,
        schema_violation=False,
        status="ok",
        failure_class="unclassified" if passed else "wrong_enum",
    )


class StubEvaluator:
    """Answers from a table: ``outcomes[genome_id][item_id]``, with a cost per genome."""

    def __init__(
        self,
        outcomes: Mapping[str, Mapping[str, bool]],
        *,
        cost: Mapping[str, float] | None = None,
        guard: BudgetGuard | None = None,
    ) -> None:
        self.outcomes = outcomes
        self.cost = dict(cost or {})
        self.guard = guard
        self.probed: list[str] = []

    async def evaluate(
        self,
        genome: TopologyGenome,
        items: Sequence[Item],
        **_kwargs: object,
    ) -> EvaluationResult:
        self.probed.append(genome.genome_id)
        passed = self.outcomes[genome.genome_id]
        cost = self.cost.get(genome.genome_id, 0.001)
        rows = tuple(
            _row(item.item_id, passed.get(item.item_id, False), cost=cost) for item in items
        )
        run = aggregate(rows, provider_mode="fixture")
        if self.guard is not None:
            self.guard.charge(item_evals=len(rows))
        return EvaluationResult(
            genome_id=genome.genome_id, metrics=run, items=rows, item_evals=len(rows)
        )


def _variant(index: int = 0, tier: str = "medium") -> TopologyGenome:
    """A distinct genome whose structure says nothing about the behaviour the stub reports.

    The prompt suffix is there to make ``genome_id`` unique — ``content_hash`` covers the graph,
    and two candidates that differ only in lineage would share an id.
    """
    base = seed_verified()
    nodes = {}
    for node_id, node in base.graph.nodes.items():
        if isinstance(node, LLMNode):
            node = LLMNode.model_validate(
                {
                    **node.model_dump(),
                    "tier": tier,
                    "system_prompt": f"{node.system_prompt}\n# v{index}",
                }
            )
        nodes[node_id] = node
    return stamp(base.model_copy(update={"graph": rebuild(base.graph, nodes=nodes)}), "test")


def _genomes(tiers: Sequence[str]) -> list[TopologyGenome]:
    return [_variant(index, tier) for index, tier in enumerate(tiers)]


async def _probe(
    genomes: Sequence[TopologyGenome],
    outcomes: Mapping[str, Mapping[str, bool]],
    *,
    cost: Mapping[str, float] | None = None,
    probe_items: Sequence[Item] | None = None,
    keep: int | None = None,
    floor: int = 2,
    min_groups: int = 2,
    guard: BudgetGuard | None = None,
) -> ProbeReport:
    items = _items(4) if probe_items is None else probe_items
    return await probe_and_dedupe(
        genomes,
        evaluator=StubEvaluator(outcomes, cost=cost, guard=guard),
        probe_items=items,
        sla=SLA,
        weights=WEIGHTS,
        keep=keep,
        floor=floor,
        min_groups=min_groups,
    )


async def test_the_probe_keeps_one_candidate_per_behaviour() -> None:
    genomes = _genomes(["medium"] * 4)
    passing = {item.item_id: True for item in _items(4)}
    mixed = {**passing, "p00": False}
    report = await _probe(
        genomes,
        {
            genomes[0].genome_id: passing,
            genomes[1].genome_id: passing,
            genomes[2].genome_id: mixed,
            genomes[3].genome_id: mixed,
        },
    )
    assert report.groups == 2
    assert len(report.kept) == 2
    assert len(report.dropped) == 2
    assert {genome.genome_id for genome in report.kept} | set(report.dropped) == {
        genome.genome_id for genome in genomes
    }
    assert report.probed == 4
    assert report.item_evals == 16


def test_two_candidates_that_answer_the_same_items_are_the_same_behaviour() -> None:
    rows = [_row("p00", True, cost=0.0), _row("p01", False, cost=0.0)]
    assert behaviour_signature(rows) == behaviour_signature(list(reversed(rows)))
    other = [_row("p00", False, cost=0.0), _row("p01", False, cost=0.0)]
    assert behaviour_signature(rows) != behaviour_signature(other)


async def test_a_group_is_represented_by_its_strongest_model() -> None:
    """The probe cannot see the items it did not sample; between equals, headroom wins."""
    genomes = [_variant(0, "small"), _variant(0, "large")]
    passing = {item.item_id: True for item in _items(4)}
    report = await _probe(
        genomes, {genome.genome_id: passing for genome in genomes}, floor=1, min_groups=1
    )
    assert [genome.genome_id for genome in report.kept] == [genomes[1].genome_id]
    assert answer_strength(genomes[1]) > answer_strength(genomes[0])


async def test_cost_decides_a_group_last_not_first() -> None:
    """Two equal behaviours on the same tier: the cheaper one represents them."""
    genomes = _genomes(["medium", "medium"])
    passing = {item.item_id: True for item in _items(4)}
    report = await _probe(
        genomes,
        {genome.genome_id: passing for genome in genomes},
        cost={genomes[0].genome_id: 0.01, genomes[1].genome_id: 0.001},
        floor=1,
        min_groups=1,
    )
    assert [genome.genome_id for genome in report.kept] == [genomes[1].genome_id]


async def test_a_pool_never_shrinks_below_the_finalist_floor() -> None:
    """One behaviour is a state, not a search: the floor refills so breeding can continue."""
    genomes = _genomes(["medium"] * 5)
    passing = {item.item_id: True for item in _items(4)}
    report = await _probe(
        genomes,
        {genome.genome_id: passing for genome in genomes},
        floor=3,
        min_groups=1,
    )
    assert report.groups == 1
    assert len(report.kept) == 3
    assert len(report.dropped) == 2


async def test_one_behaviour_in_the_whole_batch_is_not_cut() -> None:
    """No signal is not the same as no difference: a probe that separates nothing cuts nothing."""
    genomes = _genomes(["medium"] * 5)
    passing = {item.item_id: True for item in _items(4)}
    report = await _probe(
        genomes,
        {genome.genome_id: passing for genome in genomes},
        keep=3,
    )
    assert report.narrowed is False
    assert [genome.genome_id for genome in report.kept] == [
        genome.genome_id for genome in genomes[:3]
    ]
    assert report.dropped == ()


async def test_the_kept_pool_is_capped_at_the_population_size() -> None:
    genomes = _genomes(["medium"] * 4)
    probe_items = _items(4)
    outcomes = {
        genome.genome_id: {
            item.item_id: index != position for position, item in enumerate(probe_items)
        }
        for index, genome in enumerate(genomes)
    }
    report = await _probe(genomes, outcomes, keep=2)
    assert report.groups == 4
    assert len(report.kept) == 2


async def test_a_candidate_the_budget_could_not_measure_is_kept() -> None:
    """An unmeasured candidate is unknown, not redundant."""
    genomes = _genomes(["medium"] * 3)
    passing = {item.item_id: True for item in _items(4)}
    guard = BudgetGuard(max_item_evals=4, max_usd=1e9, max_usd_per_generation=1e9)
    report = await _probe(
        genomes,
        {genome.genome_id: passing for genome in genomes},
        guard=guard,
    )
    assert guard.exhausted
    assert report.probed == 1
    assert sorted(genome.genome_id for genome in report.kept) == sorted(
        genome.genome_id for genome in genomes
    )
    assert report.dropped == ()


async def test_an_empty_probe_keeps_every_candidate() -> None:
    genomes = _genomes(["medium"] * 3)
    passing = {item.item_id: True for item in _items(4)}
    report = await _probe(
        genomes,
        {genome.genome_id: passing for genome in genomes},
        probe_items=[],
    )
    assert len(report.kept) == 3
    assert report.item_evals == 0
    assert report.groups == 0


def test_the_probe_slice_is_the_head_of_asha_first_rung() -> None:
    """What the probe measures is what the first cut measures — and it is already paid for."""
    config = RunConfig.for_track("a")
    items = list(load_dataset("dev"))
    subset = rung_subsets(items, config.asha.rungs, k_min=config.asha.k_min, seed=config.run.seed)[
        config.asha.rungs[0]
    ]
    probe = _probe_slice(items, config=config, asha_seed=config.run.seed)
    assert [item.item_id for item in probe] == [
        item.item_id for item in subset[: config.diversity.probe_items]
    ]
    assert len(probe) == config.diversity.probe_items


def test_turning_the_probe_off_leaves_no_slice() -> None:
    config = RunConfig.for_track("a").model_copy(
        update={"diversity": DiversitySection(probe_items=0)}
    )
    assert _probe_slice(list(load_dataset("dev")), config=config, asha_seed=7) == []


@pytest.mark.parametrize(
    ("slots", "expected"),
    [(16, 32), (32, 64), (2, 8), (3, 8), (100, 200)],
)
def test_the_generation_walks_wider_than_the_population_it_narrows(
    slots: int, expected: int
) -> None:
    assert DiversitySection().width_for(slots) == expected


def test_a_width_factor_of_one_still_generates_the_slots_it_has() -> None:
    section = DiversitySection(width_factor=1.0, width_min=2)
    assert section.width_for(6) == 6


def test_probe_items_zero_is_the_off_switch() -> None:
    assert DiversitySection(probe_items=0).probe_items == 0
    with pytest.raises(ValueError):
        DiversitySection(probe_items=-1)


def test_a_seed_genome_has_a_tier_answer_strength_reads() -> None:
    assert answer_strength(seed_naive()) >= 0
    assert answer_strength(_variant(0, "large")) > answer_strength(_variant(0, "small"))


def test_probe_report_serializes_what_the_manifest_records() -> None:
    report = ProbeReport(kept=(), probed=12, groups=3, item_evals=96, dropped=("g_1", "g_2"))
    assert report.as_dict() == {
        "probed": 12,
        "behaviours": 3,
        "kept": 0,
        "dropped": 2,
        "item_evals": 96,
        "narrowed": True,
    }
