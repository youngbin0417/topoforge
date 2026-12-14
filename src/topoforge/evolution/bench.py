"""``topoforge bench`` — measure genomes on a split and write the evidence report (SPEC §9.2).

The bench command is the only place allowed to read ``heldout`` (SPEC §8.0). It builds the
per-split report (``compare_report`` builds the two-run one), so the report can be strict about
what it claims:

* every number carries ``provider_mode`` and ``n_items``;
* §1 (요약) contains no number at all unless the run was ``real`` — under ``fixture``/``simulated``
  it says what was measured and what was not (AGENTS §6.1, AC-3.6);
* §4 compares the structure with SPEC §8.3's expectation for the track and explains a mismatch.

``scripts/verify_claims.py`` re-checks those rules mechanically after the fact.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..benchmarks.common.protocol import Item
from ..eval.dataset import dataset_sha256, load_dataset
from ..eval.metrics import Metrics, SlaSpec, sla_ok
from ..eval.runner import Evaluator
from ..ir import TopologyGenome
from ..runtime.provider import Provider
from .artifacts import write_json
from .compare_report import CompareResult, compare_runs
from .structure import compare_structure, expectation, structure_profile
from .tracks import TrackSetup

MODE_IS_MEASUREMENT = ("real",)


@dataclass(frozen=True)
class BenchRow:
    """One genome's bench outcome."""

    label: str
    genome: TopologyGenome
    metrics: Metrics
    structure: Mapping[str, Any]
    labels: Mapping[str, float]
    sla_ok: bool
    violations: tuple[str, ...]

    @property
    def genome_id(self) -> str:
        return self.genome.genome_id


@dataclass(frozen=True)
class BenchResult:
    track: str
    split: str
    provider_mode: str
    rows: tuple[BenchRow, ...]
    report_path: Path
    results_path: Path


def _labels(
    track: TrackSetup, items: Sequence[Item], outputs: Sequence[Mapping[str, Any]]
) -> dict[str, float]:
    summarizer = getattr(track.track, "summarize", None)
    if callable(summarizer):
        return dict(summarizer(items, outputs))
    return {}


async def bench(
    genomes: Sequence[tuple[str, TopologyGenome]],
    *,
    track: TrackSetup,
    split: str,
    provider: Provider,
    out_root: Path,
    sla: SlaSpec | None = None,
    concurrency: int = 1,
    deadline_ms: int = 30_000,
) -> BenchResult:
    """Evaluate each genome on ``split`` and write ``{out}/bench-{track}-{split}/``."""
    budget = sla or track.sla
    items = load_dataset(split, track=track.track_id, allow_heldout=True)
    evaluator = Evaluator(
        provider=provider,
        track=track.track,
        sla=budget,
        concurrency=concurrency,
        deadline_ms=deadline_ms,
        tools=track.registry(),
    )
    rows: list[BenchRow] = []
    for label, genome in genomes:
        result = await evaluator.evaluate(genome, items, record_outputs=True)
        violations: list[str] = []
        if not sla_ok(result.metrics, budget):
            violations.append("sla")
        labels = _labels(track, items, result.outputs)
        rows.append(
            BenchRow(
                label=label,
                genome=genome,
                metrics=result.metrics,
                structure=structure_profile(genome.graph),
                labels=labels,
                sla_ok=sla_ok(result.metrics, budget),
                violations=tuple(violations),
            )
        )
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    out_dir = out_root / f"bench-{track.track_id}-{split}"
    report = _render(
        track=track,
        split=split,
        stamp=stamp,
        items=items,
        rows=rows,
        sla=budget,
        provider_mode=provider.mode,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    results_path = write_json(
        out_dir / "results.json",
        {
            "track": track.track_id,
            "split": split,
            "generated_at": stamp,
            "provider_mode": provider.mode,
            "n_items": len(items),
            "dataset_sha256": dataset_sha256(list(items)),
            "sla": budget.model_dump(mode="json"),
            "rows": [
                {
                    "label": row.label,
                    "genome_id": row.genome_id,
                    "metrics": row.metrics.as_report_row(),
                    "labels": row.labels,
                    "structure": row.structure,
                    "sla_ok": row.sla_ok,
                }
                for row in rows
            ],
        },
    )
    return BenchResult(
        track=track.track_id,
        split=split,
        provider_mode=provider.mode,
        rows=tuple(rows),
        report_path=out_dir / "report.md",
        results_path=results_path,
    )


def _render(
    *,
    track: TrackSetup,
    split: str,
    stamp: str,
    items: Sequence[Item],
    rows: Sequence[BenchRow],
    sla: SlaSpec,
    provider_mode: str,
) -> str:
    measured = provider_mode in MODE_IS_MEASUREMENT
    lines: list[str] = [
        f"# TopoForge bench — track {track.track_id}, split `{split}`",
        "",
        f"- 조건: `provider_mode={provider_mode}`, `track={track.track_id}`, "
        f"`n_items={len(items)}`, split=`{split}`, `generated_at={stamp}`",
        f"- 데이터: `{dataset_sha256(list(items))}`",
        f"- SLA: pass_rate ≥ {sla.min_pass_rate}, p95 ≤ {sla.max_p95_latency_ms} ms, "
        f"cost ≤ ${sla.max_cost_usd_per_run}, "
        f"schema_violation ≤ {sla.max_schema_violation_rate}",
        "",
        "## 1. 요약",
        "",
    ]
    if measured:
        best = max(rows, key=lambda row: row.metrics.pass_rate)
        lines.extend(
            [
                f"- 최선 게놈: `{best.genome_id}` ({best.label})",
                f"- pass_rate `{best.metrics.pass_rate:.3f}` "
                f"[real, n_items={best.metrics.n_items}]",
                f"- p95 `{best.metrics.p95_latency_ms:.1f} ms` "
                f"[real, n_items={best.metrics.n_items}]",
                f"- cost/run `${best.metrics.cost_usd_per_run:.6f}` "
                f"[real, n_items={best.metrics.n_items}]",
            ]
        )
    else:
        lines.extend(
            [
                "- **측정하지 않음** — `provider_mode`가 `real`이 아니므로 정확도·지연·비용을 "
                "요약 지표로 올리지 않는다 (AGENTS §6.1).",
                f"- 확인한 것: 스키마 준수·노드 실행 순서·툴 호출·구조 (`track {track.track_id}`, "
                f"`n_items={len(items)}`, `provider_mode={provider_mode}`).",
                "- AC-3.1·AC-3.2([T2])는 `TF_ALLOW_REAL=1` + 실 키로 다시 측정해야 한다.",
            ]
        )
    lines.extend(
        [
            "",
            "## 2. 항목 지표",
            "",
            "| genome | label | pass_rate | p95 (ms) | cost/run | schema_violation "
            "| provider_mode | n_items | sla_ok |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )
    for row in rows:
        metrics = row.metrics
        lines.append(
            f"| `{row.genome_id}` | {row.label} | {metrics.pass_rate:.3f} | "
            f"{metrics.p95_latency_ms:.1f} | {metrics.cost_usd_per_run:.6f} | "
            f"{metrics.schema_violation_rate:.3f} | {metrics.provider_mode} | {metrics.n_items} | "
            f"{str(row.sla_ok).lower()} |"
        )
    labels_present = any(row.labels for row in rows)
    if labels_present:
        # ``n_items`` is already a column above; repeating it widens the row for nothing.
        keys = sorted({key for row in rows for key in row.labels} - {"n_items"})
        lines.extend(
            [
                "",
                "## 3. 트랙 라벨 지표",
                "",
                "| genome | " + " | ".join(keys) + " | provider_mode | n_items |",
                "|---|" + "---|" * len(keys) + "---|---|",
            ]
        )
        for row in rows:
            cells = " | ".join(f"{row.labels.get(key, 0.0):.3f}" for key in keys)
            lines.append(
                f"| `{row.genome_id}` | {cells} | {row.metrics.provider_mode} | "
                f"{row.metrics.n_items} |"
            )
    lines.extend(["", "## 4. 구조 대조 (§8.3 예상)", ""])
    for row in rows:
        table, notes = compare_structure(row.structure, track.track_id)
        lines.append(f"### `{row.genome_id}` ({row.label})")
        lines.append("")
        structure = json.dumps(row.structure, ensure_ascii=False, sort_keys=True)
        lines.append(f"- 구조: {structure}")
        lines.append("")
        lines.append("| 항목 | 실제 | 예상과 일치 |")
        lines.append("|---|---|---|")
        for name, actual, ok in table:
            lines.append(f"| {name} | {actual} | {'일치' if ok else '불일치'} |")
        lines.append("")
        if notes:
            lines.extend(f"- {note}" for note in notes)
            lines.append("")
        if all(ok for _, _, ok in table):
            lines.append("- 불일치 없음.")
            lines.append("")
    lines.extend(
        [
            "## 5. 재현",
            "",
            "```bash",
            f"uv run topoforge bench --track {track.track_id} --split {split} --run <run_id>",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


__all__ = [
    "BenchResult",
    "BenchRow",
    "CompareResult",
    "bench",
    "compare_runs",
    "compare_structure",
    "expectation",
    "structure_profile",
]
