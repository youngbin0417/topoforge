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
from ..benchmarks.track_a.scoring import TRACK_A
from ..config import RunConfig
from ..errors import EvalError
from ..eval.budget import BudgetGuard
from ..eval.cache import EvalCache
from ..eval.dataset import dataset_sha256, load_dataset
from ..eval.metrics import Metrics, fitness
from ..eval.runner import Evaluator
from ..eval.scheduler import run_asha
from ..ir import TopologyGenome
from ..mutator import (
    CROSSOVERS,
    STRUCTURAL_MUTATIONS,
    MutationAttempt,
    MutationContext,
    apply_crossover,
    apply_operator,
    dedupe,
    elitism,
    tournament,
)
from ..runtime.provider import Provider, provider_from_mode
from ..seeds import build_seeds
from .artifacts import GenerationRecord, render_report, write_run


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
    size: int,
    rejected: list[dict[str, Any]],
) -> list[TopologyGenome]:
    population = dedupe(seeds)
    seen = {genome.content_hash() for genome in population}
    budget = max(16, size * 8)
    attempts = 0
    while len(population) < size and attempts < budget:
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
) -> list[TopologyGenome]:
    weights = (config.mutation.structural, config.mutation.crossover)
    total = sum(weights)
    offspring: list[TopologyGenome] = []
    attempts = 0
    limit = max(1, config.run.offspring) * config.mutation.max_attempts
    while len(offspring) < config.run.offspring and attempts < limit:
        attempts += 1
        if len(scored) < 2 or total <= 0:
            break
        parent, _ = tournament(
            scored, key=lambda pair: pair[1], k=config.evolution.tournament_k, rng=rng
        )
        use_crossover = total > 0 and rng.random() * total >= weights[0]
        if use_crossover and len(population) >= 2:
            other, _ = tournament(
                scored, key=lambda pair: pair[1], k=config.evolution.tournament_k, rng=rng
            )
            operator = CROSSOVERS[rng.randrange(len(CROSSOVERS))]
            attempt = apply_crossover(operator, parent, other, rng, ctx)
        else:
            mutation = STRUCTURAL_MUTATIONS[rng.randrange(len(STRUCTURAL_MUTATIONS))]
            attempt = apply_operator(mutation, parent, rng, ctx)
        _record_rejection(attempt, rejected)
        if attempt.genome is None:
            continue
        digest = attempt.genome.content_hash()
        if digest in seen:
            continue
        seen.add(digest)
        offspring.append(attempt.genome)
    return offspring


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
    if config.run.track != "a":
        raise NotImplementedError(f"Phase 2 evolves track 'a' only (asked '{config.run.track}')")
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
        track=TRACK_A,
        sla=config.sla,
        cache=EvalCache(seed=config.run.seed),
        concurrency=config.run.concurrency,
        deadline_ms=config.run.deadline_ms,
        guard=guard,
    )
    ctx = MutationContext(
        max_nodes=config.mutation.max_nodes,
        max_prompt_growth=config.mutation.max_prompt_growth,
    )
    rng = random.Random(config.run.seed)
    rejected: list[dict[str, Any]] = []
    metrics_by_id: dict[str, Metrics] = {}
    seed_metrics: list[tuple[str, Metrics]] = []
    records: list[GenerationRecord] = []
    budget_truncated = False
    baseline_evals = 0

    population = _initial_population(
        build_seeds(config.run.track),
        rng=rng,
        ctx=ctx,
        size=config.run.population,
        rejected=rejected,
    )
    seen = {genome.content_hash() for genome in population}
    archive = Archive(
        GridSpec.for_track(
            config.run.track,
            cost_bins=config.archive.cost_bins,
            latency_bins=config.archive.latency_bins,
        ),
        sla=config.sla,
        weights=config.fitness,
        track=config.run.track,
    )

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
                    sla=config.sla,
                    weights=config.fitness,
                    track=config.run.track,
                )
            # Seeds measured on the full split are archive material in their own right: they keep
            # a run that dies on budget from ending with nothing to report.
            for seed_genome in baseline:
                archive.insert(seed_genome, metrics_by_id[seed_genome.genome_id], 0)
        result = await run_asha(
            candidates,
            items,
            evaluator,
            sla=config.sla,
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
            (genome, fitness(metrics_by_id[genome.genome_id], config.sla, config.fitness))
            for genome in candidates
            if genome.genome_id in metrics_by_id
        ]
        if not scored:
            raise EvalError("no candidate produced metrics; evaluation is broken")
        # Only the final-rung survivors are comparable: everyone else was measured on a subset.
        by_id = {genome.genome_id: genome for genome in candidates}
        finalists = [
            (by_id[genome_id], fitness(metrics_by_id[genome_id], config.sla, config.fitness))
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
            (genome, fitness(metrics_by_id[genome.genome_id], config.sla, config.fitness))
            for genome in population
            if genome.genome_id in metrics_by_id
        ]
        offspring = _breed(
            population,
            pool,
            rng=rng,
            ctx=ctx,
            config=config,
            seen=seen,
            rejected=rejected,
        )
        if not offspring:
            break
        population = offspring

    best_elite = _choose_best(archive, config)
    if best_elite is None:
        raise EvalError("archive stayed empty; nothing to report")
    best_metrics = best_elite.metrics
    pareto = pareto_document(
        archive.elites(),
        sla=config.sla,
        weights=config.fitness,
        track=config.run.track,
        generated_at=stamp,
    )
    notes = [
        (
            "샌드박스 격리(별도 프로세스 + rlimit, SPEC §5.7)는 Phase 3 범위다: "
            "평가는 in-process로 실행됐다."
        ),
        (
            "AC-2.4·AC-2.8은 실 제공자 실행([T2])이 필요하다. "
            "이 실행의 pass_rate는 성능 주장이 아니다."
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
    )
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


def _choose_best(archive: Archive, config: RunConfig) -> Elite | None:
    elites = archive.elites()
    if not elites:
        return None
    return select(elites, config.emit.objective, sla=config.sla, weights=config.fitness)


def run_evolve(config: RunConfig, **kwargs: Any) -> EvolutionResult:
    """Blocking wrapper for the CLI and scripts."""
    return asyncio.run(evolve(config, **kwargs))


__all__ = ["EvolutionResult", "default_provider", "evolve", "run_evolve"]
