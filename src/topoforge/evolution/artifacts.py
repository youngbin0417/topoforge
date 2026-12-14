"""Run artifacts: manifest, per-generation population, archive, pareto, report (SPEC §10).

``runs/`` is gitignored; what it holds is evidence, and evidence has to be readable without the
process that wrote it. Every number in ``report.md`` carries ``provider_mode`` and ``n_items``,
because AGENTS §6.1 forbids a bare number.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..eval.metrics import Metrics
from ..eval.scheduler import RungOutcome
from ..ir import TopologyGenome

#: The single-prompt seed a comparison report measures the evolved graph against.
BASELINE_LABEL = "seed:naive"


@dataclass(frozen=True)
class GenerationRecord:
    generation: int
    best_genome_id: str
    best_fitness: float
    best_metrics: Metrics
    evaluated: int
    survivors: int
    item_evals: int
    archive_coverage: int
    rungs: tuple[RungOutcome, ...]
    budget_truncated: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "generation": self.generation,
            "best_genome_id": self.best_genome_id,
            "best_fitness": self.best_fitness,
            "evaluated": self.evaluated,
            "survivors": self.survivors,
            "item_evals": self.item_evals,
            "archive_coverage": self.archive_coverage,
            "budget_truncated": self.budget_truncated,
            "rungs": [
                {
                    "rung": rung.rung,
                    "subset_size": rung.subset_size,
                    "evidence_size": rung.evidence_size,
                    "executed": rung.executed,
                    "survivors": list(rung.survivors),
                }
                for rung in self.rungs
            ],
            "metrics": self.best_metrics.as_report_row(),
        }


def write_json(path: Path, payload: Mapping[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


def write_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path


def write_run(
    run_dir: Path,
    *,
    manifest: Mapping[str, Any],
    generations: Sequence[GenerationRecord],
    archive_document: Mapping[str, Any],
    pareto_document: Mapping[str, Any],
    best: TopologyGenome,
    best_metrics: Metrics,
    rejected: Sequence[Mapping[str, Any]],
    report_body: str,
    baselines: Mapping[str, Any] | None = None,
) -> Path:
    write_json(run_dir / "manifest.json", manifest)
    write_json(run_dir / "archive" / "archive.json", archive_document)
    write_json(run_dir / "pareto.json", pareto_document)
    write_json(run_dir / "best.genome.json", best.model_dump(mode="json"))
    write_json(run_dir / "artifacts" / "metrics.json", best_metrics.model_dump(mode="json"))
    if baselines is not None:
        write_json(run_dir / "artifacts" / "baselines.json", baselines)
    write_jsonl(run_dir / "mutations_rejected.jsonl", rejected)
    for record in generations:
        write_json(
            run_dir / f"generation_{record.generation:03d}" / "population.json",
            {"generation": record.generation, **record.as_dict()},
        )
    (run_dir / "report.md").write_text(report_body, encoding="utf-8")
    return run_dir


def render_report(
    *,
    run_id: str,
    track: str,
    provider_mode: str,
    dataset_summary: Mapping[str, Any],
    best_genome_id: str,
    best_metrics: Metrics,
    seed_metrics: Sequence[tuple[str, Metrics]],
    generations: Sequence[GenerationRecord],
    archive_coverage: int,
    archive_capacity: int,
    pareto_document: Mapping[str, Any],
    budget: Mapping[str, Any],
    notes: Sequence[str] = (),
    reflections: Sequence[Mapping[str, Any]] = (),
) -> str:
    """The run's ``report.md``: what was measured, with what conditions, and what was not."""
    front = pareto_document.get("front", [])
    lines: list[str] = [
        f"# TopoForge evolve — run `{run_id}`",
        "",
        f"- 조건: `provider_mode={provider_mode}`, `track={track}`, "
        f"`n_items={dataset_summary.get('n_items')}`, split=`{dataset_summary.get('split')}`",
        f"- 데이터: `{dataset_summary.get('dataset_sha256')}`",
        "",
        "## 1. 요약",
        "",
        f"- 최선 게놈: `{best_genome_id}`",
        f"- pass_rate `{best_metrics.pass_rate:.3f}` "
        f"[{provider_mode}, n_items={best_metrics.n_items}]",
        f"- p95 `{best_metrics.p95_latency_ms:.1f} ms` "
        f"[{provider_mode}, {best_metrics.latency_source}, n_items={best_metrics.n_items}]",
        f"- cost/run `${best_metrics.cost_usd_per_run:.6f}` "
        f"[{provider_mode}, n_items={best_metrics.n_items}]",
        f"- schema_violation_rate `{best_metrics.schema_violation_rate:.3f}` "
        f"[{provider_mode}, n_items={best_metrics.n_items}]",
        "",
        "## 2. 시드 (전체 split)",
        "",
        "| genome | pass_rate | p95 (ms) | cost/run | provider_mode | n_items |",
        "|---|---|---|---|---|---|",
    ]
    for genome_id, metrics in seed_metrics:
        lines.append(
            f"| `{genome_id}` | {metrics.pass_rate:.3f} | {metrics.p95_latency_ms:.1f} | "
            f"{metrics.cost_usd_per_run:.6f} | {metrics.provider_mode} | {metrics.n_items} |"
        )
    best_seed = max((metrics.pass_rate for _, metrics in seed_metrics), default=0.0)
    delta = best_metrics.pass_rate - best_seed
    lines.extend(
        [
            "",
            f"최고 시드 대비 pass_rate 변화: `{delta:+.3f}` "
            f"[{provider_mode}, n_items={best_metrics.n_items}]",
            "",
            "## 3. 세대",
            "",
            "| gen | best genome | fitness | pass_rate | n_items | item_evals | archive |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for record in generations:
        lines.append(
            f"| {record.generation} | `{record.best_genome_id}` | {record.best_fitness:.4f} | "
            f"{record.best_metrics.pass_rate:.3f} | {record.best_metrics.n_items} | "
            f"{record.item_evals} | {record.archive_coverage}/{archive_capacity} |"
        )
    lines.extend(
        [
            "",
            "## 4. 아카이브 · 파레토",
            "",
            f"- 아카이브 커버리지: `{archive_coverage}/{archive_capacity}`",
            f"- 파레토 프론트: `{len(front)}`개, "
            f"`sla_satisfied={str(pareto_document.get('sla_satisfied')).lower()}`",
            "",
            "| rank | genome | pass_rate | p95 (ms) | cost/run | provider_mode | n_items |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for entry in front:
        lines.append(
            f"| {entry['rank']} | `{entry['genome_id']}` | {entry['pass_rate']:.3f} | "
            f"{entry['p95_latency_ms']:.1f} | {entry['cost_usd_per_run']:.6f} | "
            f"{entry['provider_mode']} | {entry['n_items']} |"
        )
    lines.extend(
        [
            "",
            "## 5. 예산",
            "",
            f"- item_evals `{budget.get('item_evals')}` / `{budget.get('max_item_evals')}`",
            f"- usd `${budget.get('usd')}` / `${budget.get('max_usd')}`",
            f"- budget_truncated `{str(budget.get('truncated')).lower()}`"
            f" (tripped: {budget.get('tripped') or 'none'})",
            "",
            "## 6. 검증하지 못한 것",
            "",
        ]
    )
    if notes:
        lines.extend(f"- {note}" for note in notes)
    else:
        lines.append("- 없음")
    lines.extend(["", "## 7. 반성 변이 근거", ""])
    if reflections:
        lines.extend(
            [
                "| failure_class | correction | items | model | tokens in/out | cost |",
                "|---|---|---|---|---|---|",
            ]
        )
        for hint in reflections:
            lines.append(
                f"| `{hint.get('failure_class')}` | {hint.get('correction')} "
                f"| {hint.get('items')} |"
                f" `{hint.get('model')}` | {hint.get('tokens_in')}/{hint.get('tokens_out')} |"
                f" ${hint.get('cost_usd')} |"
            )
    else:
        lines.append(
            "- 제공자 기반 반성 힌트 없음 (`provider_mode=fixture`: R 연산은 고정 문장을 쓴다)."
        )
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "BASELINE_LABEL",
    "GenerationRecord",
    "render_report",
    "write_json",
    "write_jsonl",
    "write_run",
]
