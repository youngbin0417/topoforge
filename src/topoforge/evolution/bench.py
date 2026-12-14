"""``topoforge bench`` — measure genomes on a split and write the evidence report (SPEC §9.2).

The bench command is the only place allowed to read ``heldout`` (SPEC §8.0), and it is the only
place a *report* is built, so the report can be strict about what it claims:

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
from ..ir import Graph, LLMNode, TopologyGenome
from ..runtime.provider import Provider
from .artifacts import write_json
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


def structure_profile(graph: Graph) -> dict[str, Any]:
    """Node count, parallel width and tiers — the three axes §8.3 compares."""
    kinds: dict[str, int] = {}
    for node in graph.nodes.values():
        kinds[node.kind] = kinds.get(node.kind, 0) + 1
    depth = {node_id: 1 for node_id in graph.nodes}
    changed = True
    while changed:
        changed = False
        for edge in graph.edges:
            if depth[edge.src.node] + 1 > depth.get(edge.dst.node, 0):
                depth[edge.dst.node] = depth[edge.src.node] + 1
                changed = True
    tiers = sorted({node.tier for node in graph.nodes.values() if isinstance(node, LLMNode)})
    fanout_width = max(
        (node.branches for node in graph.nodes.values() if node.kind == "fanout"), default=1
    )
    return {
        "node_count": len(graph.nodes),
        "kinds": dict(sorted(kinds.items())),
        "depth": max(depth.values()) if depth else 0,
        "llm_count": kinds.get("llm", 0),
        "llm_tiers": tiers,
        "fanout_width": fanout_width,
        "has_router": kinds.get("router", 0) > 0,
        "has_tool": kinds.get("tool", 0) > 0,
        "has_verifier": kinds.get("verifier", 0) > 0,
        "max_loop_iterations": graph.max_loop_iterations,
    }


def expectation(track: str) -> dict[str, Any]:
    """SPEC §8.3's expected shape per track."""
    if track == "b":
        return {
            "shape": "flat",
            "max_node_count": 6,
            "max_depth": 4,
            "llm_count": 1,
            "llm_tiers": ["small", "nano"],
            "wants_router": True,
            "wants_tool": True,
            "wants_verifier": True,
            "parallel_allowed": False,
        }
    return {
        "shape": "deep",
        "min_node_count": 2,
        "min_depth": 2,
        "llm_count": 1,
        "llm_tiers": ["medium", "large"],
        "wants_router": False,
        "wants_tool": False,
        "wants_verifier": True,
        "parallel_allowed": True,
    }


def compare_structure(
    profile: Mapping[str, Any], track: str
) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """Rows of ``(항목, 실제, 일치)`` plus one explanation per mismatch (AC-3.7)."""
    want = expectation(track)
    rows: list[tuple[str, str, bool]] = []
    notes: list[str] = []

    if track == "b":
        flat = (
            profile["depth"] <= want["max_depth"]
            and profile["node_count"] <= want["max_node_count"]
        )
        rows.append(
            ("구조(flat)", f"depth {profile['depth']}, nodes {profile['node_count']}", flat)
        )
        if not flat:
            notes.append(
                "Track B의 3초 예산은 깊은 사슬을 허용하지 않는다. depth가 예상보다 큰 이유는 "
                "분기 병합이나 repair 노드가 붙었기 때문이며, p95가 SLA 안이면 구조만으로 "
                "탈락은 아니다."
            )
    else:
        deep = (
            profile["depth"] >= want["min_depth"]
            and profile["node_count"] >= want["min_node_count"]
        )
        rows.append(
            ("구조(deep)", f"depth {profile['depth']}, nodes {profile['node_count']}", deep)
        )
        if not deep:
            notes.append(
                "Track A는 근거 검증이 필요해 검증 노드가 있는 깊은 구조를 기대한다. 한 노드짜리 "
                "구조는 schema_violation_rate가 낮을 때만 정당화된다."
            )

    rows.append(
        (
            "LLM 수",
            str(profile["llm_count"]),
            profile["llm_count"] == want["llm_count"],
        )
    )
    if profile["llm_count"] != want["llm_count"]:
        notes.append(
            f"LLM 노드가 {profile['llm_count']}개다. 예상은 {want['llm_count']}개였고, 차이는 "
            "분해(S-7)나 병렬화(S-2) 또는 fanout 복제 때문이다."
        )
    tiers_ok = (
        bool(set(profile["llm_tiers"]) & set(want["llm_tiers"])) if profile["llm_tiers"] else False
    )
    rows.append(("tier", ", ".join(profile["llm_tiers"]) or "-", tiers_ok))
    if not tiers_ok:
        notes.append(
            f"tier가 {profile['llm_tiers']}다. 예상은 {want['llm_tiers']}이며, SLA를 만족하는 한 "
            "더 싼 tier는 개선이지만 정확도 손실은 리포트 숫자로만 판단한다."
        )
    rows.append(
        (
            "router",
            "있음" if profile["has_router"] else "없음",
            profile["has_router"] == want["wants_router"],
        )
    )
    if profile["has_router"] != want["wants_router"]:
        notes.append(
            "router가 없다. Track B는 입력을 결정적으로 나눠야 3초/비용 예산을 지킬 수 있어 "
            "S-5 또는 seed:router가 후보이며, 없는 구조는 모든 항목에 같은 비용을 쓴다."
            if track == "b"
            else "router가 있다. Track A의 예상 구조에는 없지만, 긴 문서만 비싼 모델로 보내는 "
            "분기는 근거 검증을 해치지 않는다."
        )
    rows.append(
        (
            "검색 툴",
            "있음" if profile["has_tool"] else "없음",
            profile["has_tool"] == want["wants_tool"],
        )
    )
    if profile["has_tool"] != want["wants_tool"]:
        notes.append(
            "검색 툴이 없다. 러너북 top-1은 검색 없이 맞힐 수 없으므로 R-4가 후보가 된다."
            if track == "b"
            else "검색 툴이 있다. Track A의 예상 구조에는 없지만 인용 실패(context_insufficient)를 "
            "줄이는 방향이며, 비용은 리터럴 숫자로만 판단한다."
        )
    rows.append(
        (
            "검증 노드",
            "있음" if profile["has_verifier"] else "없음",
            profile["has_verifier"] == want["wants_verifier"],
        )
    )
    if profile["has_verifier"] != want["wants_verifier"]:
        notes.append(
            "검증 노드가 없다. 스키마 위반이 그대로 출력으로 나가므로 S-1/R-3가 후보가 된다."
        )
    parallel = profile["fanout_width"] > 1
    if track == "b" and parallel:
        notes.append(
            "Track B에 fanout이 있다. 3초 예산에서 병렬 fanout은 위험한 변이(§8.3)이며, p95가 "
            "SLA를 넘으면 emit 대상에서 빠진다."
        )
    if track == "a" and not parallel:
        notes.append(
            "Track A에 fanout이 없다(허용 범위). 정확도 상한을 올리려면 S-2가 후보가 된다."
        )
    return rows, notes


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


def _tiers(profile: Mapping[str, Any]) -> str:
    return ", ".join(profile["llm_tiers"]) or "-"


def _presence(value: bool) -> str:
    return "있음" if value else "없음"


def compare_runs(run_a: Path, run_b: Path, *, out_root: Path) -> Path:
    """Write the two-track comparison report AC-3.7 asks for."""
    entries: dict[str, dict[str, Any]] = {}
    for track, run_dir in (("a", run_a), ("b", run_b)):
        manifest_path = run_dir / "manifest.json"
        genome_path = run_dir / "best.genome.json"
        if not manifest_path.is_file() or not genome_path.is_file():
            raise FileNotFoundError(f"{run_dir} is not a run directory (manifest/best genome)")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        genome = TopologyGenome.model_validate_json(genome_path.read_text(encoding="utf-8"))
        metrics_path = run_dir / "artifacts" / "metrics.json"
        metrics = (
            json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else {}
        )
        entries[track] = {
            "run_id": manifest.get("run_id", str(run_dir)),
            "manifest": manifest,
            "genome": genome,
            "metrics": metrics,
            "structure": structure_profile(genome.graph),
        }
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    lines = [
        "# Track A vs Track B — 구조 대조",
        "",
        f"- generated_at: `{stamp}`",
        "- 각 값의 조건은 해당 run의 `manifest.json`(`provider_mode`, `n_items`)을 따른다.",
        "",
        "## 1. 최종 구조",
        "",
        "| 항목 | Track A | Track B | §8.3 예상 |",
        "|---|---|---|---|",
    ]
    a, b = entries["a"]["structure"], entries["b"]["structure"]
    lines.extend(
        [
            f"| genome | `{entries['a']['genome'].genome_id}` "
            f"| `{entries['b']['genome'].genome_id}` | — |",
            f"| 노드 수 | {a['node_count']} | {b['node_count']} | A 깊게 / B 얇게 |",
            f"| 깊이 | {a['depth']} | {b['depth']} | A > B |",
            f"| LLM 수 | {a['llm_count']} | {b['llm_count']} | 각 1 |",
            f"| tier | {_tiers(a)} | {_tiers(b)} | A medium/large · B small |",
            f"| fanout 폭 | {a['fanout_width']} | {b['fanout_width']} | B는 1 권장 |",
            f"| router | {_presence(a['has_router'])} | {_presence(b['has_router'])} | B 필요 |",
            f"| 검색 툴 | {_presence(a['has_tool'])} | {_presence(b['has_tool'])} | B 필요 |",
            "",
            "## 2. 숫자 (조건 포함)",
            "",
            "| track | pass_rate | p95 (ms) | cost/run | provider_mode | n_items | run |",
            "|---|---|---|---|---|---|---|",
        ]
    )
    for track in ("a", "b"):
        metrics = entries[track]["metrics"]
        lines.append(
            f"| {track} | {float(metrics.get('pass_rate', 0.0)):.3f} | "
            f"{float(metrics.get('p95_latency_ms', 0.0)):.1f} | "
            f"{float(metrics.get('cost_usd_per_run', 0.0)):.6f} | "
            f"{metrics.get('provider_mode', '?')} | {metrics.get('n_items', 0)} | "
            f"`{entries[track]['run_id']}` |"
        )
    lines.extend(["", "## 3. 불일치 설명", ""])
    explained = 0
    for track in ("a", "b"):
        table, notes = compare_structure(entries[track]["structure"], track)
        mismatches = [name for name, _, ok in table if not ok]
        if not mismatches:
            continue
        explained += 1
        lines.append(f"- track {track}: {', '.join(mismatches)}")
        lines.extend(f"  - {note}" for note in notes)
    if explained == 0:
        lines.append("- 없음: 두 트랙 모두 §8.3 예상 구조와 일치한다.")
    lines.extend(
        [
            "",
            "## 4. 한계",
            "",
            "- 두 run의 `provider_mode`가 `real`이 아니면 이 표는 구조 비교일 뿐 "
            "성능 비교가 아니다.",
            "- Track B의 라벨 지표(cause macro-F1 등)는 `topoforge bench` 리포트가 계산한다.",
            "",
        ]
    )
    out_dir = out_root / "compare"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_json(
        out_dir / "compare.json",
        {
            "generated_at": stamp,
            "tracks": {
                track: {
                    "run_id": entries[track]["run_id"],
                    "genome_id": entries[track]["genome"].genome_id,
                    "structure": entries[track]["structure"],
                    "metrics": entries[track]["metrics"],
                }
                for track in ("a", "b")
            },
        },
    )
    return path


__all__ = [
    "BenchResult",
    "BenchRow",
    "bench",
    "compare_runs",
    "compare_structure",
    "expectation",
    "structure_profile",
]
