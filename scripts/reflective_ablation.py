"""Reflective-mutation ablation (SPEC §12 AC-3.3).

Runs the same evolution with and without the R operators, over the same seeds, and reports whether
removing them lowers the final fitness by more than the seed-to-seed spread. The provider is the
*simulated* triage stand-in, not a model: the numbers here are ``provider_mode=simulated``, which
AGENTS §6.1 says can never be quoted as accuracy or cost. What the script can establish is the
structural claim — reflection changes where the search ends up — and nothing more.

    uv run python scripts/reflective_ablation.py --seeds 5 --generations 3 --items 40

Writes ``runs/ablation/{stamp}/summary.{md,json}`` (gitignored) and prints the same table.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
from datetime import datetime
from pathlib import Path

from topoforge.benchmarks.track_b.dataset import generate_dev, write_items
from topoforge.config import (
    ArchiveSection,
    AshaSection,
    DatasetSection,
    EvolutionSection,
    MutationSection,
    RunConfig,
    RunSection,
)
from topoforge.eval.metrics import FitnessWeights, ci95, fitness
from topoforge.eval.simulated import SimulatedTriageProvider
from topoforge.evolution import evolve
from topoforge.evolution.tracks import setup_for


def _config(*, seed: int, reflective: float, dataset: Path, generations: int) -> RunConfig:
    setup = setup_for("b")
    return RunConfig(
        run=RunSection(
            track="b",
            seed=seed,
            generations=generations,
            population=8,
            offspring=8,
            max_item_evals=60_000,
            max_usd=50.0,
            max_usd_per_generation=50.0,
            concurrency=8,
            deadline_ms=8_000,
            provider_mode="simulated",
        ),
        sla=setup.sla,
        dataset=DatasetSection(split="dev", path=str(dataset)),
        asha=AshaSection(rungs=(0.5, 1.0), eta=3, k_min=12, finalists=2, repeats=1),
        archive=ArchiveSection(cost_bins=8, latency_bins=8, calibrate=False),
        mutation=MutationSection(
            structural=6.0, reflective=reflective, crossover=2.0, max_nodes=12, max_attempts=8
        ),
        evolution=EvolutionSection(elitism=1, tournament_k=3, patience=5, improvement_epsilon=1e-3),
        fitness=FitnessWeights(),
    )


async def _one(
    seed: int, reflective: float, dataset: Path, generations: int
) -> tuple[float, float, int]:
    config = _config(seed=seed, reflective=reflective, dataset=dataset, generations=generations)
    result = await evolve(
        config,
        write=False,
        provider_factory=lambda: SimulatedTriageProvider(seed=seed),
    )
    weights = FitnessWeights()
    score = fitness(result.best_metrics, config.sla, weights)
    reflective_ops = sum(
        1
        for operator in result.best.lineage.operators
        if operator.startswith(("R-1", "R-2", "R-3", "R-4"))
    )
    return score, result.best_metrics.pass_rate, reflective_ops


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--generations", type=int, default=3)
    parser.add_argument("--items", type=int, default=40)
    parser.add_argument("--out", type=Path, default=Path("runs") / "ablation")
    args = parser.parse_args(argv)

    stamp = datetime.now().astimezone().strftime("%Y-%m-%dT%H-%M-%S")
    out_dir = args.out / stamp
    out_dir.mkdir(parents=True, exist_ok=True)
    dataset = write_items(out_dir / f"dev_{args.items}.jsonl", generate_dev(count=args.items))

    arms: dict[str, list[dict[str, float]]] = {"with-r": [], "no-r": []}
    for seed in range(1, args.seeds + 1):
        for arm, weight in (("with-r", 5.0), ("no-r", 0.0)):
            score, pass_rate, ops = await _one(seed, weight, dataset, args.generations)
            arms[arm].append(
                {"seed": float(seed), "fitness": score, "pass_rate": pass_rate, "r_ops": float(ops)}
            )
            print(
                f"seed {seed} {arm:6s} fitness {score:.4f} pass_rate {pass_rate:.3f} "
                f"reflective_ops {ops}",
                flush=True,
            )

    summary: dict[str, object] = {}
    for arm, rows in arms.items():
        fitnesses = [row["fitness"] for row in rows]
        mean, half = ci95(fitnesses)
        summary[arm] = {
            "n": len(rows),
            "fitness_mean": mean,
            "fitness_ci95": half,
            "fitness_values": fitnesses,
            "pass_rate_mean": statistics.mean(row["pass_rate"] for row in rows),
            "reflective_ops": [row["r_ops"] for row in rows],
        }
    lower = summary["no-r"]["fitness_mean"] - summary["with-r"]["fitness_mean"]  # type: ignore[operator]
    with_ci = summary["with-r"]["fitness_ci95"]  # type: ignore[index]
    no_ci = summary["no-r"]["fitness_ci95"]  # type: ignore[index]
    overlap = abs(lower) <= (float(with_ci) + float(no_ci))
    verdict = (
        "R 제거 시 fitness 하락, 95% CI 겹치지 않음"
        if lower > 0 and not overlap
        else (
            "R 제거 시 fitness 하락했으나 95% CI가 겹친다 (구조 근거로만 쓴다)"
            if lower > 0
            else "R 유무의 fitness 차이를 이 실행에서 분리하지 못했다"
        )
    )
    payload = {
        "generated_at": stamp,
        "provider_mode": "simulated",
        "track": "b",
        "generations": args.generations,
        "items": args.items,
        "seeds": args.seeds,
        "summary": summary,
        "delta_no_minus_with": lower,
        "verdict": verdict,
    }
    (out_dir / "summary.json").write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    lines = [
        "# 반성 변이 ablation (AC-3.3)",
        "",
        "- provider_mode: `simulated` (모델 아님, 성능 주장 불가)",
        f"- track: `b`, dev items `{args.items}`, generations `{args.generations}`, "
        f"seeds `{args.seeds}`",
        "",
        "| arm | fitness mean | 95% CI | pass_rate mean | R 연산(최선 게놈 계보) |",
        "|---|---|---|---|---|",
    ]
    for arm in ("with-r", "no-r"):
        entry = summary[arm]
        lines.append(
            f"| {arm} | {entry['fitness_mean']:.4f} | ±{entry['fitness_ci95']:.4f} | "
            f"{entry['pass_rate_mean']:.3f} | {entry['reflective_ops']} |"
        )
    lines.extend(["", f"- no-r minus with-r = `{lower:+.4f}`", f"- 판정: {verdict}", ""])
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print()
    print("\n".join(lines[3:]))
    print(f"artifacts: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
