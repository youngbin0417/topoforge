"""``topoforge bench-compare`` — the comparison report and Pareto chart (AC-3.7).

One command, two files in the same directory:

* ``report.md`` — the single-prompt baseline against the evolved graph and the Pareto front, with
  an evidence tier on every row (``[T0]`` fixture/simulated, ``[T1]`` replay, ``[T2]`` real);
* ``pareto.svg`` — the frontier drawn with stdlib only (``pareto_chart``), so the report works in
  the base install and renders on GitHub.

The rules that make the report worth quoting are the ones ``scripts/verify_claims.py`` re-checks:
every number sits in a table that carries ``provider_mode`` and ``n_items``, and the summary holds
a number only when the run was ``real``. A comparison of two ``fixture`` runs is a structure
comparison, and §1 says so instead of printing a delta that looks like an accuracy gain.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from ..archive.pareto import dominates
from ..eval.metrics import Metrics, ProviderMode, SlaSpec
from ..ir import TopologyGenome
from .artifacts import BASELINE_LABEL, write_json
from .pareto_chart import Axis, ChartPanel, ChartPoint, PointKind, render_pareto_chart
from .structure import compare_structure, structure_profile

EVIDENCE: dict[str, str] = {
    "fixture": "T0",
    "simulated": "T0",
    "replay": "T1",
    "real": "T2",
}
BASELINE_FILE = Path("artifacts") / "baselines.json"
_AXES: tuple[Axis, ...] = ("cost", "latency")
_MODES: tuple[str, ...] = ("fixture", "replay", "real", "simulated")


def evidence_tag(provider_mode: str) -> str:
    """``[T0]`` for a structural run, ``[T2]`` only for a real measurement (AGENTS §6.1)."""
    return f"[{EVIDENCE.get(provider_mode, 'T0')}]"


def is_measurement(provider_mode: str) -> bool:
    return provider_mode == "real"


@dataclass(frozen=True)
class Candidate:
    """One row of evidence: metrics plus what they belong to."""

    label: str
    genome_id: str
    metrics: Metrics
    generation: int | None = None
    rank: int | None = None

    @property
    def evidence(self) -> str:
        return evidence_tag(self.metrics.provider_mode)

    def chart_label(self) -> str:
        if self.rank is not None:
            return f"R{self.rank} {self.genome_id.rsplit('_', 1)[-1][:6]}"
        return self.label


@dataclass(frozen=True)
class TrackComparison:
    track: str
    run_id: str
    provider_mode: str
    n_items: int
    split: str
    sla: SlaSpec
    structure: Mapping[str, Any]
    best: Candidate
    baseline: Candidate | None
    front: tuple[Candidate, ...]
    dominated: tuple[Candidate, ...]
    sla_satisfied: bool
    archive_coverage: str

    @property
    def evidence(self) -> str:
        return evidence_tag(self.provider_mode)


@dataclass(frozen=True)
class CompareResult:
    report_path: Path
    chart_path: Path
    json_path: Path
    x_axis: Axis
    document: Mapping[str, Any]


def _metric_fields() -> tuple[str, ...]:
    return tuple(Metrics.model_fields)


def _metrics(payload: Mapping[str, Any]) -> Metrics:
    """Build ``Metrics`` from a report-shaped dict, ignoring the keys that are not metrics."""
    fields = _metric_fields()
    return Metrics.model_validate({name: payload[name] for name in fields if name in payload})


def _mode(manifest: Mapping[str, Any]) -> ProviderMode:
    value = manifest.get("provider_mode", "fixture")
    return cast(ProviderMode, value if value in _MODES else "fixture")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _baseline(run_dir: Path) -> Candidate | None:
    """The single-prompt seed the evolution run measured on the full split."""
    path = run_dir / BASELINE_FILE
    if not path.is_file():
        return None
    payload = _read_json(path)
    rows = [
        Candidate(
            label=str(row.get("label", BASELINE_LABEL)),
            genome_id=str(row.get("genome_id", "")),
            metrics=_metrics(row.get("metrics") or {}),
        )
        for row in payload.get("rows", [])
        if isinstance(row, Mapping)
    ]
    if not rows:
        return None
    naive = next((row for row in rows if row.label == BASELINE_LABEL), None)
    return naive or min(rows, key=lambda row: row.metrics.cost_usd_per_run)


def load_track(run_dir: Path, track: str) -> TrackComparison:
    """Read one run directory into the rows the comparison report needs."""
    manifest_path = run_dir / "manifest.json"
    genome_path = run_dir / "best.genome.json"
    if not manifest_path.is_file() or not genome_path.is_file():
        raise FileNotFoundError(f"{run_dir} is not a run directory (manifest/best genome)")
    manifest = _read_json(manifest_path)
    if not isinstance(manifest, Mapping):
        raise FileNotFoundError(f"{manifest_path} is not a manifest object")
    genome = TopologyGenome.model_validate_json(genome_path.read_text(encoding="utf-8"))
    dataset = manifest.get("dataset") or {}
    mode = _mode(manifest)
    n_items = int(dataset.get("n_items") or 0)
    sla = SlaSpec.model_validate(manifest.get("sla") or {})
    metrics_path = run_dir / "artifacts" / "metrics.json"
    best_metrics = (
        _metrics(_read_json(metrics_path))
        if metrics_path.is_file()
        else Metrics(provider_mode=mode, n_items=n_items)
    )
    archive = manifest.get("archive") or {}
    coverage = f"{archive.get('coverage', 0)}/{archive.get('capacity', 0)}"

    pareto_path = run_dir / "pareto.json"
    pareto = _read_json(pareto_path) if pareto_path.is_file() else {}
    front: list[Candidate] = []
    for entry in pareto.get("front", []):
        if not isinstance(entry, Mapping) or not entry.get("genome_id"):
            continue
        rank = entry.get("rank")
        front.append(
            Candidate(
                label=f"R{rank}" if rank is not None else "front",
                genome_id=str(entry["genome_id"]),
                metrics=_metrics(entry),
                generation=entry.get("generation"),
                rank=rank,
            )
        )

    archive_path = run_dir / "archive" / "archive.json"
    cells = _read_json(archive_path).get("cells", []) if archive_path.is_file() else []
    on_front = {candidate.genome_id for candidate in front}
    dominated: list[Candidate] = []
    for cell in cells:
        if not isinstance(cell, Mapping) or not cell.get("genome_id"):
            continue
        genome_id = str(cell["genome_id"])
        if genome_id in on_front or genome_id == genome.genome_id:
            continue
        dominated.append(
            Candidate(
                label=genome_id,
                genome_id=genome_id,
                metrics=_metrics(cell),
                generation=cell.get("generation"),
            )
        )
    dominated.sort(key=lambda row: (-row.metrics.pass_rate, row.metrics.cost_usd_per_run))

    return TrackComparison(
        track=track,
        run_id=str(manifest.get("run_id", run_dir.name)),
        provider_mode=mode,
        n_items=n_items,
        split=str(dataset.get("split", "?")),
        sla=sla,
        structure=structure_profile(genome.graph),
        best=Candidate(label="진화 최선", genome_id=genome.genome_id, metrics=best_metrics),
        baseline=_baseline(run_dir),
        front=tuple(front),
        dominated=tuple(dominated),
        sla_satisfied=bool(pareto.get("sla_satisfied", False)),
        archive_coverage=coverage,
    )


def _cell(value: float) -> str:
    return f"{value:.3f}"


def _cost_cell(value: float) -> str:
    return f"{value:.6f}"


def _latency_cell(value: float) -> str:
    return f"{value:.1f}"


def _genome_cell(row: Candidate) -> str:
    return f"`{row.genome_id}`"


def _evidence_cells(row: Candidate) -> str:
    """The three numbers every table repeats, without the pipes around them."""
    metrics = row.metrics
    return (
        f"{_cell(metrics.pass_rate)} | {_latency_cell(metrics.p95_latency_ms)} | "
        f"{_cost_cell(metrics.cost_usd_per_run)}"
    )


def _dominators(candidate: Candidate, front: Sequence[Candidate]) -> list[Candidate]:
    return [entry for entry in front if dominates(entry.metrics, candidate.metrics)]


def _summary(tracks: Sequence[TrackComparison]) -> list[str]:
    measured = [track for track in tracks if is_measurement(track.provider_mode)]
    if len(measured) == len(tracks):
        lines = ["측정 조건: 두 run 모두 `provider_mode=real`([T2])."]
        for track in tracks:
            best = track.best
            note = f"- Track {track.track.upper()}: 최선 `{best.genome_id}`"
            rate = _cell(best.metrics.pass_rate)
            note += f" pass_rate `{rate}` [real, n_items={best.metrics.n_items}]"
            if track.baseline is not None:
                delta = best.metrics.pass_rate - track.baseline.metrics.pass_rate
                note += f", 베이스라인 대비 `{delta:+.3f}`"
            lines.append(note)
        return lines
    return [
        "- **측정하지 않음** — `provider_mode`가 `real`이 아닌 run이 있어 정확도·지연·비용을 "
        "요약 수치로 올리지 않는다 (AGENTS §6.1).",
        "- 비교한 것: 후보 구성, 파레토 프론티어와 지배 관계, §8.3 구조. 모든 값에 "
        "`provider_mode`·`n_items`·근거 등급을 붙였다.",
        "- `[T2]`가 필요하면 `TF_ALLOW_REAL=1`과 실 키로 두 run을 다시 돌린 뒤 이 명령을 다시 "
        "실행한다.",
    ]


def _baseline_section(tracks: Sequence[TrackComparison]) -> list[str]:
    lines = [
        "베이스라인은 `seed:naive`(LLM 1회, 검증·검색 없음)다. evolution이 run 시작 때 전체 "
        "split에서 측정해 `artifacts/baselines.json`에 남긴 값을 읽는다.",
        "",
        "| track | 후보 | pass_rate | p95 (ms) | cost/run | Δ pass_rate | 근거 | provider_mode "
        "| n_items |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    missing: list[str] = []
    mismatched: list[str] = []
    for track in tracks:
        rows: list[Candidate] = []
        if track.baseline is not None:
            rows.append(track.baseline)
        else:
            missing.append(track.track)
        rows.append(track.best)
        for row in rows:
            is_baseline = track.baseline is not None and row is track.baseline
            name = (
                f"베이스라인 `{row.label}` {_genome_cell(row)}"
                if is_baseline
                else f"{row.label} {_genome_cell(row)}"
            )
            if not is_baseline and track.baseline is not None:
                delta = row.metrics.pass_rate - track.baseline.metrics.pass_rate
                delta_cell = f"`{delta:+.3f}`"
            else:
                delta_cell = "—"
            lines.append(
                f"| {track.track} | {name} | {_evidence_cells(row)} | {delta_cell} "
                f"| {row.evidence} | {row.metrics.provider_mode} | {row.metrics.n_items} |"
            )
        if track.baseline is not None and track.baseline.metrics.n_items != (
            track.best.metrics.n_items
        ):
            mismatched.append(
                f"- track {track.track}: 베이스라인 `n_items={track.baseline.metrics.n_items}`, "
                f"최선 `n_items={track.best.metrics.n_items}` — 측정 항목 수가 달라 Δ는 같은 "
                "조건의 비교가 아니다 (ASHA 마지막 rung이 일부 항목만 실행했을 수 있다)."
            )
    if missing:
        lines.append("")
        for track_id in missing:
            lines.append(
                f"- track {track_id}: `{BASELINE_FILE.as_posix()}`이 없어 베이스라인 비교를 "
                "생략한다. 이 run은 베이스라인을 남기기 전 형식이므로 `topoforge evolve`로 다시 "
                "실행하면 기록된다."
            )
    if mismatched:
        lines.append("")
        lines.extend(mismatched)
    return lines


def _front_section(tracks: Sequence[TrackComparison]) -> list[str]:
    lines = [
        "`pareto.json`의 3목적(pass_rate↑, cost↓, p95↓) 비지배 집합이다. "
        "`sla_satisfied=false`는 SLA를 만족하는 후보가 없어 전체 아카이브에서 뽑았다는 뜻이다.",
        "",
        "| track | rank | genome | pass_rate | p95 (ms) | cost/run | generation | 근거 "
        "| provider_mode | n_items |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    empty: list[str] = []
    for track in tracks:
        if not track.front:
            empty.append(
                f"- track {track.track}: 프론티어가 비어 있다(아카이브 {track.archive_coverage})."
            )
            continue
        for row in track.front:
            generation = "—" if row.generation is None else str(row.generation)
            rank = "—" if row.rank is None else str(row.rank)
            lines.append(
                f"| {track.track} | {rank} | {_genome_cell(row)} | {_evidence_cells(row)} "
                f"| {generation} | {row.evidence} | {row.metrics.provider_mode} "
                f"| {row.metrics.n_items} |"
            )
    if empty:
        lines.append("")
        lines.extend(empty)
    return lines


def _dominated_section(tracks: Sequence[TrackComparison]) -> list[str]:
    lines = [
        "아카이브에 남았지만 프론티어에 없는 후보. `지배한 후보`는 3목적에서 이 후보보다 나쁘지 "
        "않고 하나는 더 좋은 프론티어 후보다.",
        "",
        "| track | genome | pass_rate | p95 (ms) | cost/run | 지배한 후보 | 근거 | provider_mode "
        "| n_items |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    empty: list[str] = []
    for track in tracks:
        if not track.dominated:
            empty.append(
                f"- track {track.track}: 없음 — 아카이브의 모든 엘리트가 프론티어에 있다 "
                f"(아카이브 {track.archive_coverage})."
            )
            continue
        for row in track.dominated:
            winners = _dominators(row, track.front)
            names = ", ".join(_genome_cell(winner) for winner in winners[:2]) or "—"
            if len(winners) > 2:
                names += f" 외 {len(winners) - 2}"
            lines.append(
                f"| {track.track} | {_genome_cell(row)} | {_evidence_cells(row)} | {names} "
                f"| {row.evidence} | {row.metrics.provider_mode} | {row.metrics.n_items} |"
            )
    if empty:
        lines.append("")
        lines.extend(empty)
    return lines


def _structure_section(tracks: Sequence[TrackComparison]) -> list[str]:
    first, second = tracks
    a, b = first.structure, second.structure
    tiers_a = ", ".join(a["llm_tiers"]) or "-"
    tiers_b = ", ".join(b["llm_tiers"]) or "-"
    presence = {True: "있음", False: "없음"}
    return [
        "| 항목 | Track A | Track B | §8.3 예상 |",
        "|---|---|---|---|",
        f"| genome | `{first.best.genome_id}` | `{second.best.genome_id}` | — |",
        f"| 노드 수 | {a['node_count']} | {b['node_count']} | A 깊게 / B 얇게 |",
        f"| 깊이 | {a['depth']} | {b['depth']} | A > B |",
        f"| LLM 수 | {a['llm_count']} | {b['llm_count']} | 각 1 |",
        f"| tier | {tiers_a} | {tiers_b} | A medium/large · B small |",
        f"| fanout 폭 | {a['fanout_width']} | {b['fanout_width']} | B는 1 권장 |",
        f"| router | {presence[bool(a['has_router'])]} | {presence[bool(b['has_router'])]} "
        "| B 필요 |",
        f"| 검색 툴 | {presence[bool(a['has_tool'])]} | {presence[bool(b['has_tool'])]} | B 필요 |",
    ]


def _mismatch_section(tracks: Sequence[TrackComparison]) -> list[str]:
    lines: list[str] = []
    for track in tracks:
        table, notes = compare_structure(track.structure, track.track)
        mismatches = [name for name, _, ok in table if not ok]
        if not mismatches:
            continue
        lines.append(f"- track {track.track}: {', '.join(mismatches)}")
        lines.extend(f"  - {note}" for note in notes)
    if not lines:
        lines.append("- 없음: 두 트랙 모두 §8.3 예상 구조와 일치한다.")
    return lines


def _flat_axis_notes(tracks: Sequence[TrackComparison], axis: Axis) -> list[str]:
    """Say it plainly when every candidate sits on one x value (a fixture run costs $0)."""
    notes: list[str] = []
    for track in tracks:
        rows = (*track.front, track.best)
        values = [
            row.metrics.cost_usd_per_run if axis == "cost" else row.metrics.p95_latency_ms
            for row in rows
        ]
        if values and max(values) <= 0:
            notes.append(
                f"- track {track.track}: 모든 후보의 `{_x_text(axis)}`가 0"
                f"(`{track.provider_mode}`)이라 x축이 한 점에 모인다. `--x-axis latency`로 "
                "지연을 보면 후보가 갈린다."
            )
    return notes


def _x_text(axis: Axis) -> str:
    return "cost_usd_per_run" if axis == "cost" else "p95_latency_ms"


def _chart_panel(track: TrackComparison, axis: Axis) -> ChartPanel:
    def value(metrics: Metrics) -> float:
        return metrics.cost_usd_per_run if axis == "cost" else metrics.p95_latency_ms

    def point(row: Candidate, kind: PointKind, label: str) -> ChartPoint:
        generation = "" if row.generation is None else f"generation={row.generation}"
        return ChartPoint(
            kind=kind,
            label=label,
            genome_id=row.genome_id,
            x=value(row.metrics),
            y=row.metrics.pass_rate,
            provider_mode=row.metrics.provider_mode,
            n_items=row.metrics.n_items,
            evidence=row.evidence,
            rank=row.rank,
            detail=generation,
        )

    points: list[ChartPoint] = []
    if track.baseline is not None:
        points.append(point(track.baseline, "baseline", "baseline"))
    for row in track.front:
        kind: PointKind = "best" if row.genome_id == track.best.genome_id else "front"
        points.append(point(row, kind, "best" if kind == "best" else row.chart_label()))
    if not any(item.genome_id == track.best.genome_id for item in points):
        points.append(point(track.best, "best", "best"))
    points.extend(point(row, "dominated", "") for row in track.dominated)
    subtitle = f"run `{track.run_id}` · provider_mode={track.provider_mode} · {track.evidence}"
    if not track.sla_satisfied:
        subtitle += " · SLA 충족 후보 없음"
    span = max((item.x for item in points), default=0.0)
    if span <= 0:
        axis_name = "cost" if axis == "cost" else "p95"
        subtitle += f" · {axis_name} 폭 0(한 점에 모임)"
    return ChartPanel(
        title=f"Track {track.track.upper()}",
        subtitle=subtitle,
        points=tuple(points),
        sla_min_pass_rate=track.sla.min_pass_rate,
    )


def render_report(
    tracks: Sequence[TrackComparison],
    *,
    stamp: str,
    x_axis: Axis,
    chart_name: str,
) -> str:
    """The comparison report: baseline, frontier, dominated rows, structure, limits."""
    lines: list[str] = [
        "# Track A vs Track B — bench-compare",
        "",
        f"- generated_at: `{stamp}`",
        f"- 비교 축: x = `{_x_text(x_axis)}` · y = `pass_rate` (`--x-axis cost|latency`)",
        "- 근거 등급: `[T0]` 구조 검증(fixture·simulated) · `[T1]` 리플레이(replay) · "
        "`[T2]` 실측(real) — AGENTS §6.1",
        "- 조건: 각 값의 `provider_mode`·`n_items`·split은 해당 run의 `manifest.json`을 따른다.",
        f"- 산출물: 이 문서 · `{chart_name}`",
        "",
        "## 1. 요약",
        "",
        *_summary(tracks),
        "",
        "## 2. 베이스라인 대비 (단일 프롬프트 → 진화 그래프)",
        "",
        *_baseline_section(tracks),
        "",
        "## 3. 파레토 프론티어",
        "",
        *_front_section(tracks),
        "",
        "## 4. 지배된 후보",
        "",
        *_dominated_section(tracks),
        "",
        "## 5. 구조 대조 (§8.3 예상)",
        "",
        *_structure_section(tracks),
        "",
        "## 6. 불일치 설명",
        "",
        *_mismatch_section(tracks),
        "",
        "## 7. 차트",
        "",
        f"- `{chart_name}` — 두 트랙을 나란히 그린다. x = `{_x_text(x_axis)}`, y = `pass_rate`.",
        "- 프론티어는 계단선, 베이스라인은 주황 사각형, 방출 대상은 초록 다이아몬드, 지배된 "
        "후보는 회색 원이다.",
        "- 점에 마우스를 올리면 genome·`provider_mode`·`n_items`·근거 등급이 뜬다(`<title>`). "
        "라벨은 점 옆에 직접 찍어 hover 없이도 읽힌다.",
        "- 배경은 투명하고 색은 라이트/다크 양쪽에서 읽히도록 골랐으며, 렌더러가 지원하면 "
        "`prefers-color-scheme`로 보정한다.",
        "- SVG는 표준 라이브러리만으로 만든다(의존성 추가 없음).",
        *_flat_axis_notes(tracks, x_axis),
        "",
        "## 8. 한계",
        "",
        "- 두 run의 `provider_mode`가 `real`이 아니면 이 리포트의 숫자는 구조·순위 비교일 뿐 "
        "성능 비교가 아니다.",
        "- 행마다 `n_items`가 다를 수 있다. 베이스라인과 최선의 항목 수가 다르면 Δ는 같은 조건의 "
        "비교가 아니다.",
        "- 프론티어는 run이 끝난 시점의 아카이브에 대한 것이다. 아카이브 커버리지가 낮으면 "
        "프론티어도 작다.",
        "- y축은 `pass_rate`다. Track B의 라벨 지표(cause macro-F1 등)는 `topoforge bench` "
        "리포트가 계산한다.",
        "",
        "## 9. 재현",
        "",
        "```bash",
        f"uv run topoforge bench-compare runs/{tracks[0].run_id} runs/{tracks[1].run_id} "
        f"--report-dir bench/compare --x-axis {x_axis}",
        "uv run python scripts/verify_claims.py bench/compare/report.md",
        "```",
        "",
    ]
    return "\n".join(lines)


def compare_runs(
    run_a: Path,
    run_b: Path,
    *,
    out_root: Path = Path("bench"),
    report_dir: Path | None = None,
    x_axis: Axis = "cost",
    generated_at: str | None = None,
) -> CompareResult:
    """Write ``report.md``, ``pareto.svg`` and ``compare.json`` for two runs (AC-3.7)."""
    if x_axis not in _AXES:
        raise ValueError(f"x_axis must be one of {_AXES}, got {x_axis!r}")
    tracks = (load_track(run_a, "a"), load_track(run_b, "b"))
    stamp = generated_at or datetime.now().astimezone().isoformat(timespec="seconds")
    out_dir = report_dir or (out_root / "compare")
    report_path = out_dir / "report.md"
    chart_path = out_dir / "pareto.svg"
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        render_report(tracks, stamp=stamp, x_axis=x_axis, chart_name=chart_path.name),
        encoding="utf-8",
    )
    chart_path.write_text(
        render_pareto_chart(
            [_chart_panel(track, x_axis) for track in tracks],
            title="TopoForge bench-compare — 파레토 프론티어",
            x_axis=x_axis,
        ),
        encoding="utf-8",
    )
    document: dict[str, Any] = {
        "generated_at": stamp,
        "x_axis": x_axis,
        "tracks": {
            track.track: {
                "run_id": track.run_id,
                "genome_id": track.best.genome_id,
                "provider_mode": track.provider_mode,
                "evidence": track.evidence,
                "n_items": track.n_items,
                "structure": track.structure,
                "metrics": track.best.metrics.as_report_row(),
                "baseline": (
                    None
                    if track.baseline is None
                    else {
                        "label": track.baseline.label,
                        "genome_id": track.baseline.genome_id,
                        "metrics": track.baseline.metrics.as_report_row(),
                    }
                ),
                "sla_satisfied": track.sla_satisfied,
                "front": [
                    {
                        "rank": row.rank,
                        "genome_id": row.genome_id,
                        "generation": row.generation,
                        "metrics": row.metrics.as_report_row(),
                    }
                    for row in track.front
                ],
                "dominated": [
                    {"genome_id": row.genome_id, "metrics": row.metrics.as_report_row()}
                    for row in track.dominated
                ],
            }
            for track in tracks
        },
    }
    json_path = write_json(out_dir / "compare.json", document)
    return CompareResult(
        report_path=report_path,
        chart_path=chart_path,
        json_path=json_path,
        x_axis=x_axis,
        document=document,
    )


__all__ = [
    "BASELINE_LABEL",
    "Candidate",
    "CompareResult",
    "TrackComparison",
    "compare_runs",
    "evidence_tag",
    "is_measurement",
    "load_track",
    "render_report",
]
