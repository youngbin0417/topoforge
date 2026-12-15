"""The evolution loop: seeds → mutate → ASHA → archive → next generation (SPEC §5.6, §6).

Budget is spent in ASHA rungs, so a generation does not need a full sweep to rank its offspring.
Elites enter the archive with the metrics of the *final rung* only: a genome measured on 10% of
the dev set is not comparable with one measured on 100%, and putting both in the same grid would
invent differences that a rerun cannot reproduce.

``provider_mode`` travels with every number this writes. Under ``fixture`` the numbers describe
structure, never accuracy (AGENTS §6.1).
"""

from __future__ import annotations

import asyncio
import os
import platform
import random
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pydantic

from .. import __version__
from ..archive import Archive, Elite, GridSpec, pareto_document, select
from ..config import RunConfig
from ..errors import EvalError
from ..eval.budget import BudgetGuard
from ..eval.cache import EvalCache
from ..eval.dataset import dataset_sha256, load_dataset
from ..eval.metrics import Metrics, SlaSpec, fitness
from ..eval.results import ItemResult
from ..eval.runner import Evaluator
from ..eval.scheduler import run_asha, rung_subsets
from ..ir import TopologyGenome
from ..mutator import (
    CROSSOVERS,
    REFLECTIVE_MUTATIONS,
    STRUCTURAL_MUTATIONS,
    FailureTrace,
    MutationAttempt,
    MutationContext,
    ReflectionEvidence,
    TraceSpan,
    apply_crossover,
    apply_operator,
    dedupe,
    elitism,
    tournament,
)
from ..runtime.provider import Provider, provider_from_mode
from ..seeds import build_seeds
from .artifacts import BASELINE_LABEL, GenerationRecord, render_report, write_run
from .diversity import ProbeReport, probe_and_dedupe
from .reflection import propose_hints
from .tracks import TrackSetup, setup_for


@dataclass(frozen=True)
class EvolutionResult:
    run_id: str
    run_dir: Path
    best: TopologyGenome
    best_metrics: Metrics
    archive: Archive
    pareto: dict[str, Any]
    generations: tuple[GenerationRecord, ...]
    item_evals: int
    budget_truncated: bool
    manifest: dict[str, Any]


def _moment() -> datetime:
    return datetime.now().astimezone()


def _run_id(track: str, seed: int, moment: datetime) -> str:
    return f"{moment.strftime('%Y-%m-%dT%H-%M-%S')}_{track}_seed{seed}"


def _git_commit() -> str:
    root = Path(__file__).resolve().parents[3]
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - git may be absent
        return "unknown"
    return completed.stdout.strip() or "unknown"


def default_provider(config: RunConfig) -> Provider:
    """Build the provider the config asks for; keys come from ``.env`` only (D-1)."""
    if config.run.provider_mode == "simulated":
        from ..eval.simulated import SimulatedTriageProvider

        return SimulatedTriageProvider(seed=config.run.seed)
    return provider_from_mode(
        config.run.provider_mode,
        base_url=os.environ.get("TF_BASE_URL") or None,
        api_key=os.environ.get("TF_API_KEY") or None,
        timeout_ms=config.run.deadline_ms,
    )


def _initial_population(
    seeds: Sequence[TopologyGenome],
    *,
    rng: random.Random,
    ctx: MutationContext,
    width: int,
    rejected: list[dict[str, Any]],
) -> list[TopologyGenome]:
    """Seeds plus a mutation walk wide enough to probe for distinct behaviours.

    The walk stops at ``width`` rather than at the population size: the probe step that follows
    keeps one candidate per behaviour, and a walk that stopped at the population size would have
    nothing left to choose between.
    """
    population = dedupe(seeds)
    seen = {genome.content_hash() for genome in population}
    budget = max(16, width * 8)
    attempts = 0
    while len(population) < width and attempts < budget:
        attempts += 1
        parent = population[rng.randrange(len(population))]
        operator = STRUCTURAL_MUTATIONS[rng.randrange(len(STRUCTURAL_MUTATIONS))]
        attempt = apply_operator(operator, parent, rng, ctx)
        _record_rejection(attempt, rejected)
        if attempt.genome is None:
            continue
        digest = attempt.genome.content_hash()
        if digest in seen:
            continue
        seen.add(digest)
        population.append(attempt.genome)
    return population


def _record_rejection(attempt: MutationAttempt, rejected: list[dict[str, Any]]) -> None:
    if attempt.accepted:
        return
    rejected.append(
        {
            "operator": attempt.operator,
            "reason": attempt.reason,
            "codes": list(attempt.error_codes()),
        }
    )


def _breed(
    population: Sequence[TopologyGenome],
    scored: Sequence[tuple[TopologyGenome, float]],
    *,
    rng: random.Random,
    ctx: MutationContext,
    config: RunConfig,
    seen: set[str],
    rejected: list[dict[str, Any]],
    width: int,
) -> list[TopologyGenome]:
    weights = (
        config.mutation.structural,
        config.mutation.reflective if ctx.evidence is not None else 0.0,
        config.mutation.crossover,
    )
    total = sum(weights)
    offspring: list[TopologyGenome] = []
    attempts = 0
    limit = max(1, width) * config.mutation.max_attempts
    while len(offspring) < width and attempts < limit:
        attempts += 1
        if len(scored) < 2 or total <= 0:
            break
        parent, _ = tournament(
            scored, key=lambda pair: pair[1], k=config.evolution.tournament_k, rng=rng
        )
        draw = rng.random() * total
        if draw >= weights[0] + weights[1] and len(population) >= 2:
            other, _ = tournament(
                scored, key=lambda pair: pair[1], k=config.evolution.tournament_k, rng=rng
            )
            operator = CROSSOVERS[rng.randrange(len(CROSSOVERS))]
            attempt = apply_crossover(operator, parent, other, rng, ctx)
        elif draw >= weights[0]:
            reflective = REFLECTIVE_MUTATIONS[rng.randrange(len(REFLECTIVE_MUTATIONS))]
            attempt = apply_operator(reflective, parent, rng, ctx)
        else:
            structural = STRUCTURAL_MUTATIONS[rng.randrange(len(STRUCTURAL_MUTATIONS))]
            attempt = apply_operator(structural, parent, rng, ctx)
        _record_rejection(attempt, rejected)
        if attempt.genome is None:
            continue
        digest = attempt.genome.content_hash()
        if digest in seen:
            continue
        seen.add(digest)
        offspring.append(attempt.genome)
    return offspring


def _evidence(
    failures: Sequence[ItemResult], *, genome_id: str, limit: int = 80
) -> ReflectionEvidence:
    """Turn the final rung's failed item rows into the digest reflective mutation reads."""
    traces = [
        FailureTrace(
            item_id=item.item_id,
            failure_class=item.failure_class,
            genome_id=genome_id,
            spans=tuple(
                TraceSpan(
                    node=span.node,
                    kind=span.kind,
                    status=span.status,
                    latency_ms=span.latency_ms,
                    tokens_in=span.tokens_in,
                    tokens_out=span.tokens_out,
                    cost_usd=span.cost_usd,
                    error=span.error,
                )
                for span in item.spans
            ),
        )
        for item in failures[:limit]
    ]
    return ReflectionEvidence.from_traces(traces)


def _sla_for(config: RunConfig, setup: TrackSetup) -> SlaSpec:
    """The track's SLA unless the config file overrides it (a bare ``--track b`` uses B's)."""
    if config.run.track == setup.track_id and config.sla == SlaSpec():
        return setup.sla
    return config.sla


def _probe_slice(items: Sequence[Any], *, config: RunConfig, asha_seed: int) -> list[Any]:
    """The head of ASHA's own first rung: the items the first cut is decided on (SPEC §5.6).

    Taking the slice from the rung rather than from the whole split does two things. The probe
    asks the question the cut asks, so it does not drop a candidate for looking identical on
    items the cut never measures; and the items are re-measured by that rung anyway, so under the
    shared ``EvalCache`` the kept candidates' probe rows are cache hits there and the probe's
    budget goes to the candidates it dropped.
    """
    if not items or config.diversity.probe_items <= 0:
        return []
    rungs = config.asha.rungs
    subsets = rung_subsets(items, rungs, k_min=config.asha.k_min, seed=asha_seed)
    return list(subsets[rungs[0]])[: config.diversity.probe_items]


async def _diversify(
    candidates: Sequence[TopologyGenome],
    *,
    evaluator: Evaluator,
    probe_items: Sequence[Any],
    sla: SlaSpec,
    config: RunConfig,
    keep: int,
    seen: set[str],
    state: dict[str, bool],
    rejected: list[dict[str, Any]],
    log: list[dict[str, Any]],
) -> list[TopologyGenome]:
    """Probe the batch and keep one candidate per measured behaviour (SPEC §5.6).

    Without this the generation is a much narrower experiment than its size suggests: the
    structural operators add structure that does not change what the graph answers, so ASHA ends
    up cutting a tie between candidates that execute identically (``docs/phase3-verification.md``
    §3.8). ``probe_items = 0`` in the config turns the step off.
    """
    if config.diversity.probe_items <= 0 or len(candidates) <= 1 or state.get("blind", False):
        return list(candidates[:keep])
    report: ProbeReport = await probe_and_dedupe(
        candidates,
        evaluator=evaluator,
        probe_items=probe_items,
        sla=sla,
        weights=config.fitness,
        keep=keep,
        floor=max(2, config.asha.finalists),
    )
    for genome_id in report.dropped:
        rejected.append(
            {"operator": "-", "reason": "duplicate_behaviour", "codes": [], "genome": genome_id}
        )
    log.append(report.as_dict())
    if not report.narrowed:
        # The probe declined to cut, so the batch goes on as it came; the extra structures it was
        # given to choose between were never evaluated and must not block a later generation from
        # producing them (``seen`` would otherwise shrink the search for the rest of the run).
        kept_ids = {genome.genome_id for genome in report.kept}
        for genome in candidates:
            if genome.genome_id not in kept_ids:
                seen.discard(genome.content_hash())
        # A provider that cannot separate candidates (``fixture`` fails every item, so every
        # candidate has the same signature) will not start separating them because the probe was
        # run again. The run stops paying for it; ``manifest.diversity`` records the attempt.
        state["blind"] = True
    return list(report.kept)


async def evolve(
    config: RunConfig,
    *,
    out_root: Path | str = Path("runs"),
    run_id: str | None = None,
    provider_factory: Callable[[], Provider] | None = None,
    generated_at: str | None = None,
    write: bool = True,
) -> EvolutionResult:
    """Run the loop and (by default) write ``runs/{run_id}/``."""
    setup = setup_for(config.run.track)
    sla = _sla_for(config, setup)
    moment = _moment()
    identifier = run_id or _run_id(config.run.track, config.run.seed, moment)
    stamp = generated_at or moment.isoformat(timespec="seconds")
    items = load_dataset(config.dataset.split, track=config.run.track, path=config.dataset.path)
    provider = (provider_factory or (lambda: default_provider(config)))()
    guard = BudgetGuard(
        max_item_evals=config.run.max_item_evals,
        max_usd=config.run.max_usd,
        max_usd_per_generation=config.run.max_usd_per_generation,
    )
    evaluator = Evaluator(
        provider=provider,
        track=setup.track,
        sla=sla,
        cache=EvalCache(seed=config.run.seed),
        concurrency=config.run.concurrency,
        deadline_ms=config.run.deadline_ms,
        guard=guard,
        tools=setup.registry(),
    )
    ctx = MutationContext(
        max_nodes=config.mutation.max_nodes,
        max_prompt_growth=config.mutation.max_prompt_growth,
        tools=dict(setup.tool_types),
    )
    # Two streams from one seed: the initial walk and the breeding draws must not share a state,
    # or widening the generation (to give the probe something to narrow) would shift every later
    # offspring and the probe would be blamed for a different search. With separate streams a
    # wider walk that the probe declines to cut leaves the rest of the run exactly as it was.
    walk_rng = random.Random(config.run.seed)
    rng = random.Random(config.run.seed)
    rejected: list[dict[str, Any]] = []
    diversity_log: list[dict[str, Any]] = []
    probe_state: dict[str, bool] = {}
    metrics_by_id: dict[str, Metrics] = {}
    seed_metrics: list[tuple[str, Metrics]] = []
    seed_labels: dict[str, str] = {}
    records: list[GenerationRecord] = []
    budget_truncated = False
    baseline_evals = 0

    population = _initial_population(
        build_seeds(config.run.track),
        rng=walk_rng,
        ctx=ctx,
        width=config.diversity.width_for(config.run.population),
        rejected=rejected,
    )
    seen = {genome.content_hash() for genome in population}
    archive = Archive(
        GridSpec.for_track(
            config.run.track,
            cost_bins=config.archive.cost_bins,
            latency_bins=config.archive.latency_bins,
        ),
        sla=sla,
        weights=config.fitness,
        track=config.run.track,
    )
    hints: dict[str, str] = {}
    reflections: list[dict[str, object]] = []

    for generation in range(config.run.generations + 1):
        guard.start_generation()
        candidates = population
        if generation == 0:
            # A baseline on the whole split: comparing the evolved best against a seed measured
            # on 10% of the items would make the improvement meaningless.
            baseline: list[TopologyGenome] = []
            for seed_genome in build_seeds(config.run.track):
                seed_result = await evaluator.evaluate(seed_genome, items)
                if seed_result.metrics.n_items == 0:
                    break
                metrics_by_id[seed_genome.genome_id] = seed_result.metrics
                seed_metrics.append((seed_genome.genome_id, seed_result.metrics))
                seed_labels[seed_genome.genome_id] = seed_genome.lineage.operators[0]
                baseline.append(seed_genome)
                baseline_evals += seed_result.item_evals
            if not seed_metrics:
                raise EvalError("the budget was exhausted before any seed could be measured")
            if config.archive.calibrate:
                archive = Archive(
                    GridSpec.calibrate(
                        [value for _, value in seed_metrics],
                        track=config.run.track,
                        cost_bins=config.archive.cost_bins,
                        latency_bins=config.archive.latency_bins,
                    ),
                    sla=sla,
                    weights=config.fitness,
                    track=config.run.track,
                )
            # Seeds measured on the full split are archive material in their own right: they keep
            # a run that dies on budget from ending with nothing to report.
            for seed_genome in baseline:
                archive.insert(seed_genome, metrics_by_id[seed_genome.genome_id], 0)
            # The probe runs after the baseline: the reference measurement is what a truncated
            # run still has to be able to report, so it may not be the probe that eats the budget.
            population = await _diversify(
                population,
                evaluator=evaluator,
                probe_items=_probe_slice(
                    items, config=config, asha_seed=config.run.seed + generation
                ),
                sla=sla,
                config=config,
                keep=config.run.population,
                seen=seen,
                state=probe_state,
                rejected=rejected,
                log=diversity_log,
            )
            if not population:
                raise EvalError("the probe left no candidate to evaluate")
            candidates = population
        result = await run_asha(
            candidates,
            items,
            evaluator,
            sla=sla,
            weights=config.fitness,
            rungs=config.asha.rungs,
            eta=config.asha.eta,
            k_min=config.asha.k_min,
            seed=config.run.seed + generation,
            finalists=config.asha.finalists,
            repeats=config.asha.repeats,
        )
        metrics_by_id.update(result.metrics)

        for genome_id in result.survivors:
            genome = next(
                (item for item in candidates if item.genome_id == genome_id),
                None,
            )
            if genome is None:
                continue
            archive.insert(genome, metrics_by_id[genome_id], generation)

        scored = [
            (genome, fitness(metrics_by_id[genome.genome_id], sla, config.fitness))
            for genome in candidates
            if genome.genome_id in metrics_by_id
        ]
        if not scored:
            if guard.exhausted:
                # The budget ran out before this generation measured anything (a probe or the
                # rungs can trip it). What the archive already holds is the result; a run that
                # stops on budget is valid evidence (SPEC §5.11), not a crash.
                break
            raise EvalError("no candidate produced metrics; evaluation is broken")
        # Only the final-rung survivors are comparable: everyone else was measured on a subset.
        by_id = {genome.genome_id: genome for genome in candidates}
        finalists = [
            (by_id[genome_id], fitness(metrics_by_id[genome_id], sla, config.fitness))
            for genome_id in result.survivors
            if genome_id in by_id and genome_id in metrics_by_id
        ]
        ranked = finalists or scored
        best_genome, best_fitness = max(ranked, key=lambda pair: pair[1])
        records.append(
            GenerationRecord(
                generation=generation,
                best_genome_id=best_genome.genome_id,
                best_fitness=best_fitness,
                best_metrics=metrics_by_id[best_genome.genome_id],
                evaluated=len(scored),
                survivors=len(result.survivors),
                item_evals=result.item_evals + (baseline_evals if generation == 0 else 0),
                archive_coverage=archive.coverage(),
                rungs=tuple(result.rungs),
                budget_truncated=result.truncated or guard.exhausted,
            )
        )
        budget_truncated = budget_truncated or result.truncated or guard.exhausted
        if guard.exhausted:
            break

        keep = elitism(ranked, key=lambda pair: pair[1], count=config.evolution.elitism)
        # Finalists first (comparable, full-rung metrics), then the best subset-measured candidates
        # to keep the population at its configured size. A generation that keeps only its finalists
        # shrinks to one or two parents and stops exploring.
        ordering = [genome for genome, _ in keep] + [genome for genome, _ in finalists]
        ordering += [
            genome for genome, _ in sorted(scored, key=lambda pair: (-pair[1], pair[0].genome_id))
        ]
        population = dedupe(ordering)[: config.run.population]
        if generation == config.run.generations:
            break
        # Parents are drawn from the selected population, not from everything that was evaluated:
        # otherwise a genome that lost its rung still gets to reproduce.
        pool = [
            (genome, fitness(metrics_by_id[genome.genome_id], sla, config.fitness))
            for genome in population
            if genome.genome_id in metrics_by_id
        ]
        # Evidence for the next generation's reflective operators: the best genome's failures on
        # the full rung, plus (in real mode) one provider-proposed correction per class.
        evidence = _evidence(
            result.failures.get(best_genome.genome_id, ()), genome_id=best_genome.genome_id
        )
        if provider.mode == "real" and not evidence.is_empty():
            proposed, accepted = await propose_hints(provider, evidence, best_genome)
            if accepted:
                hints.update(proposed)
                reflections.extend(hint.as_dict() for hint in accepted)
                guard.charge(cost_usd=sum(hint.cost_usd for hint in accepted))
        ctx = MutationContext(
            max_nodes=config.mutation.max_nodes,
            max_prompt_growth=config.mutation.max_prompt_growth,
            tools=dict(setup.tool_types),
            evidence=None if evidence.is_empty() else evidence,
            reflection_hints=dict(hints),
        )
        offspring = _breed(
            population,
            pool,
            rng=rng,
            ctx=ctx,
            config=config,
            seen=seen,
            rejected=rejected,
            width=config.diversity.width_for(config.run.offspring),
        )
        if not offspring:
            break
        population = await _diversify(
            offspring,
            evaluator=evaluator,
            probe_items=_probe_slice(
                items, config=config, asha_seed=config.run.seed + generation + 1
            ),
            sla=sla,
            config=config,
            keep=config.run.offspring,
            seen=seen,
            state=probe_state,
            rejected=rejected,
            log=diversity_log,
        )
        if not population:
            break

    best_elite = _choose_best(archive, config, sla=sla)
    if best_elite is None:
        raise EvalError("archive stayed empty; nothing to report")
    best_metrics = best_elite.metrics
    pareto = pareto_document(
        archive.elites(),
        sla=sla,
        weights=config.fitness,
        track=config.run.track,
        generated_at=stamp,
    )
    notes = [
        (
            f"평가는 {'샌드박스 서브프로세스' if config.run.sandbox else 'in-process'}로 실행됐다"
            " (SPEC §5.7). 실 제공자 egress 프록시는 아직 없다."
        ),
        (
            f"AC-3.1·AC-3.2는 실 제공자 실행([T2])이 필요하다. track={config.run.track}의 "
            "이 pass_rate는 성능 주장이 아니다."
        ),
        (
            "반성 변이 근거는 마지막 rung의 실패 항목에서 나온다 "
            f"(최선 게놈 계보의 R 연산 "
            f"{sum(1 for op in best_elite.genome.lineage.operators if op.startswith('R-'))}개)."
        ),
    ]
    if provider.mode != "real":
        notes.insert(
            0,
            f"`provider_mode={provider.mode}` — 이 리포트의 pass_rate를 요약 지표로 인용할 수 없다"
            " (AGENTS §6.1).",
        )
    manifest: dict[str, Any] = {
        "run_id": identifier,
        "generated_at": stamp,
        "topoforge_version": __version__,
        "git_commit": _git_commit(),
        "python_version": platform.python_version(),
        "pydantic_version": pydantic.VERSION,
        "run_seed": config.run.seed,
        "track": config.run.track,
        "provider_mode": provider.mode,
        "dataset": {
            "split": config.dataset.split,
            "n_items": len(items),
            "dataset_sha256": dataset_sha256(items),
        },
        "budget": guard.as_dict(),
        "budget_truncated": budget_truncated,
        "item_evals": guard.item_evals,
        "archive": {"coverage": archive.coverage(), "capacity": archive.capacity()},
        "pareto_front": len(pareto["front"]),
        "sla": sla.model_dump(mode="json"),
        "reflections": reflections,
        "diversity": diversity_log,
        "config": config.model_dump(mode="json"),
        "notes": notes,
    }
    report = render_report(
        run_id=identifier,
        track=config.run.track,
        provider_mode=provider.mode,
        dataset_summary={
            "split": config.dataset.split,
            "n_items": len(items),
            "dataset_sha256": dataset_sha256(items),
        },
        best_genome_id=best_elite.genome.genome_id,
        best_metrics=best_metrics,
        seed_metrics=seed_metrics,
        generations=records,
        archive_coverage=archive.coverage(),
        archive_capacity=archive.capacity(),
        pareto_document=pareto,
        budget=guard.as_dict(),
        notes=notes,
        reflections=reflections,
    )
    baselines_document: dict[str, Any] = {
        "track": config.run.track,
        "generated_at": stamp,
        "baseline_label": BASELINE_LABEL,
        "rows": [
            {
                "label": seed_labels.get(genome_id, genome_id),
                "genome_id": genome_id,
                "metrics": metrics.as_report_row(),
            }
            for genome_id, metrics in seed_metrics
        ],
    }
    run_dir = Path(out_root) / identifier
    if write:
        write_run(
            run_dir,
            manifest=manifest,
            generations=records,
            archive_document=archive.to_json(generated_at=stamp),
            pareto_document=pareto,
            best=best_elite.genome,
            best_metrics=best_metrics,
            rejected=rejected,
            report_body=report,
            baselines=baselines_document,
        )
    return EvolutionResult(
        run_id=identifier,
        run_dir=run_dir,
        best=best_elite.genome,
        best_metrics=best_metrics,
        archive=archive,
        pareto=pareto,
        generations=tuple(records),
        item_evals=guard.item_evals,
        budget_truncated=budget_truncated,
        manifest=manifest,
    )


def _choose_best(archive: Archive, config: RunConfig, *, sla: SlaSpec) -> Elite | None:
    elites = archive.elites()
    if not elites:
        return None
    return select(elites, config.emit.objective, sla=sla, weights=config.fitness)


def run_evolve(config: RunConfig, **kwargs: Any) -> EvolutionResult:
    """Blocking wrapper for the CLI and scripts."""
    return asyncio.run(evolve(config, **kwargs))


__all__ = ["EvolutionResult", "default_provider", "evolve", "run_evolve"]
