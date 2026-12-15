"""Behavioural diversity: keep candidates apart before ASHA spends the budget on them (SPEC §5.6).

An 18-candidate generation is not an 18-way experiment. The structural operators decorate an
answer path without changing it — a second verifier on a schema the model already satisfies, a
vote over replicas that all return the same object, a field split that merges back into the same
object — so distinct ``content_hash`` values and distinct answer-path descriptors still *execute*
the same way. Measured on the Track A dev split, ``docs/phase3-verification.md`` §3.8 found 18
distinct structures collapsing into 4-5 distinct outcomes, which is why the ASHA cut had to break
16-way ties by ``genome_id`` and dropped the best candidate on 3 of 60 seeds.

A structural signature cannot tell those apart (every structural edit shows up in it). Only
execution can. So each candidate is fingerprinted on the head of the split ASHA's first rung will
measure, and a generation keeps one representative per probe signature: the candidates that
survive are the ones that *answer differently*, and the budget ASHA spends buys evidence instead
of decoration.

The probe slice is deliberately the **first ``probe_items`` items of ASHA's own first rung**
(``eval.scheduler.rung_subsets``) rather than a random draw from the split. Two reasons, both
measured (``docs/phase2-evolution-verification.md`` §3.5):

* the probe then asks the question the first cut asks — whether two candidates can be told apart
  on the items that decide the cut — so a candidate is not dropped for looking identical on items
  the cut never looks at (a random 8-item draw lost the best candidate's full-split score on 3 of
  60 seeds; this slice loses it on 1);
* the items are ones ASHA re-measures anyway, so under the shared ``EvalCache`` the kept
  candidates' probe rows are cache hits at the first rung and the probe costs only the candidates
  it dropped.

The probe is charged to the budget like any other evaluation (AGENTS §6.3) — it is measured work,
not a free preview. Under ``fixture`` it is cheap and deterministic; under ``real`` it costs at
most ``probe_items`` calls per dropped candidate and the budget guard caps it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..benchmarks.common.protocol import Item
from ..eval.metrics import FitnessWeights, Metrics, SlaSpec, fitness
from ..eval.results import ItemResult
from ..eval.runner import Evaluator
from ..ir import LLMNode, TopologyGenome

#: How strong a model a graph puts on its answer path; used to break a probe tie. ``nano`` cannot
#: carry structured output at all, so the ladder starts at the cheapest tier that can.
TIER_STRENGTH: dict[str, int] = {"nano": 0, "small": 1, "medium": 2, "large": 3}


@dataclass(frozen=True)
class ProbeReport:
    """What the probe found: who was kept, how many behaviours there were, and what it cost."""

    kept: tuple[TopologyGenome, ...]
    probed: int
    groups: int
    item_evals: int
    dropped: tuple[str, ...]
    narrowed: bool = True

    def as_dict(self) -> dict[str, object]:
        return {
            "probed": self.probed,
            "behaviours": self.groups,
            "kept": len(self.kept),
            "dropped": len(self.dropped),
            "item_evals": self.item_evals,
            "narrowed": self.narrowed,
        }


def behaviour_signature(rows: Sequence[ItemResult]) -> tuple[tuple[str, bool], ...]:
    """The genome's per-item outcome on the probe — what "behaves the same" means here."""
    return tuple(sorted((row.item_id, row.passed) for row in rows))


def answer_strength(genome: TopologyGenome) -> int:
    """The strongest model tier on the graph (a probe tie is broken toward headroom)."""
    return max(
        (
            TIER_STRENGTH.get(node.tier, 0)
            for node in genome.graph.nodes.values()
            if isinstance(node, LLMNode)
        ),
        default=0,
    )


def _representative(
    members: Sequence[TopologyGenome],
    metrics: dict[str, Metrics],
    *,
    sla: SlaSpec,
    weights: FitnessWeights,
) -> TopologyGenome:
    """Pick one genome for a probe signature: best on the probe, then strongest, then cheapest.

    Two candidates the probe cannot separate differ on items it did not sample. Between them the
    stronger model keeps the better chance on those items, and cost is already a term of fitness
    (and of the archive's replacement order), so it decides last instead of first.
    """
    return max(
        members,
        key=lambda genome: (
            fitness(metrics[genome.genome_id], sla, weights),
            answer_strength(genome),
            -metrics[genome.genome_id].cost_usd_per_run,
            genome.genome_id,
        ),
    )


async def probe_and_dedupe(
    candidates: Sequence[TopologyGenome],
    *,
    evaluator: Evaluator,
    probe_items: Sequence[Item],
    sla: SlaSpec,
    weights: FitnessWeights,
    keep: int | None = None,
    floor: int = 2,
    min_groups: int = 2,
    signal_prefix: int = 8,
) -> ProbeReport:
    """Fingerprint ``candidates`` on ``probe_items`` and keep one per behaviour.

    ``keep`` caps the result (the population size). ``floor`` is the least a pool may shrink to:
    when a batch does not contain that many distinct behaviours the best of the rest fill in,
    because a population of one cannot breed and a rung cannot compare a tie (SPEC §5.8).
    Candidates whose probe never ran because the budget ran out are kept, not dropped: an
    unmeasured candidate is unknown, not redundant.

    ``min_groups`` guards the narrowing itself. If the probe finds a *single* behaviour in the
    whole batch it has found no redundancy between candidates — it has found that they look alike
    on items that do not separate anything (a ``fixture`` provider fails every item, so every
    candidate has the same signature). Cutting on that would drop 29 of 32 candidates on no
    evidence, so the batch is returned as it came and nothing is recorded as a duplicate.
    ``signal_prefix`` stops the probe from paying for that discovery: if the first 8 candidates
    already show one behaviour, the rest are not measured either—a generation under a provider
    that cannot distinguish candidates costs 8 probe items, not ``width * probe_items``.
    """
    metrics: dict[str, Metrics] = {}
    signatures: dict[str, tuple[tuple[str, bool], ...]] = {}
    item_evals = 0

    def unchanged(groups: int) -> ProbeReport:
        return ProbeReport(
            kept=tuple(list(candidates[:keep]) if keep is not None else list(candidates)),
            probed=len(signatures),
            groups=groups,
            item_evals=item_evals,
            dropped=(),
            narrowed=False,
        )

    if probe_items:
        for index, genome in enumerate(candidates):
            guard = evaluator.guard
            if guard is not None and guard.exhausted:
                break
            result = await evaluator.evaluate(genome, probe_items, preparation=True)
            item_evals += result.item_evals
            metrics[genome.genome_id] = result.metrics
            signatures[genome.genome_id] = behaviour_signature(result.items)
            probed_count = index + 1
            if probed_count == signal_prefix and len(set(signatures.values())) < min_groups:
                # Eight candidates and no difference between them: stop buying measurements that
                # cannot narrow anything. The pool goes to the rungs as it came.
                return unchanged(len(set(signatures.values())))

    groups: dict[tuple[tuple[str, bool], ...], list[TopologyGenome]] = {}
    unmeasured: list[TopologyGenome] = []
    for genome in candidates:
        signature = signatures.get(genome.genome_id)
        if signature is None:
            unmeasured.append(genome)
            continue
        groups.setdefault(signature, []).append(genome)

    if len(groups) < min_groups:
        # Nothing to choose between: hand the batch over unchanged rather than invent a cut.
        return unchanged(len(groups))

    def rank(genome: TopologyGenome) -> tuple[float, str]:
        return (-fitness(metrics[genome.genome_id], sla, weights), genome.genome_id)

    chosen = [
        _representative(members, metrics, sla=sla, weights=weights) for members in groups.values()
    ]
    chosen.sort(key=rank)
    kept = [*chosen, *unmeasured]
    if len(kept) < max(1, floor):
        # One behaviour is a state, not a search. Fill the pool from the best of what the probe
        # could not tell apart so that breeding and the rung comparison still have candidates.
        taken = {genome.genome_id for genome in kept}
        rest = [
            genome
            for members in groups.values()
            for genome in members
            if genome.genome_id not in taken
        ]
        kept.extend(sorted(rest, key=rank)[: max(0, floor - len(kept))])
    kept_ids = {genome.genome_id for genome in kept}
    dropped = [
        genome.genome_id
        for members in groups.values()
        for genome in members
        if genome.genome_id not in kept_ids
    ]
    if keep is not None:
        kept = kept[:keep]
    return ProbeReport(
        kept=tuple(kept),
        probed=len(signatures),
        groups=len(groups),
        item_evals=item_evals,
        dropped=tuple(sorted(dropped)),
    )


__all__ = [
    "TIER_STRENGTH",
    "ProbeReport",
    "answer_strength",
    "behaviour_signature",
    "probe_and_dedupe",
]
