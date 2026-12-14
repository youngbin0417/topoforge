"""Emission orchestration: validate → preflight → generate → format → gate → manifest.

``emit`` is the only public entry point. It writes ``build/<track>/service/**`` plus
``artifacts/**`` and ``EVAL_REPORT.md``, and refuses to claim verification when a gate step
did not run.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import __version__
from ..errors import CompileError, EmitError
from ..ir import Diagnostic, TopologyGenome, validate_graph
from .codegen import GeneratedTree, generate_tree, preflight_diagnostics
from .gate import GateReport, run_gate
from .toolbundle import tool_signatures


@dataclass(frozen=True)
class EmissionResult:
    out_dir: Path
    manifest: dict[str, Any]
    gate: GateReport | None
    diagnostics: tuple[Diagnostic, ...]


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _hash_files(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(files[path]).hexdigest().encode())
        digest.update(b"\n")
    return "sha256:" + digest.hexdigest()


def _format_service(service_dir: Path) -> None:
    """Format generated sources once so the tree is commit-ready and hashing is stable."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("TF_")}
    completed = subprocess.run(
        [sys.executable, "-m", "ruff", "format", "--no-cache", "."],
        cwd=service_dir,
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    if completed.returncode != 0:
        raise EmitError(f"ruff format failed on the generated tree: {completed.stderr.strip()}")


def _write_tree(tree: GeneratedTree, out_dir: Path, *, clean: bool) -> Path:
    service_dir = out_dir / "service"
    artifacts_dir = out_dir / "artifacts"
    if clean:
        for directory in (service_dir, artifacts_dir):
            if directory.exists():
                shutil.rmtree(directory)
    service_dir.mkdir(parents=True, exist_ok=True)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    for relative, content in tree.files.items():
        target = out_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for relative, blob in tree.data.items():
        target = out_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    return service_dir


def _service_files(service_dir: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in sorted(service_dir.rglob("*")):
        if not path.is_file():
            continue
        if {"__pycache__", ".ruff_cache", ".pytest_cache", ".mypy_cache"} & set(path.parts):
            continue
        files[str(path.relative_to(service_dir))] = path.read_bytes()
    return files


def _structure(graph: Any) -> dict[str, Any]:
    kinds: dict[str, int] = {}
    for node in graph.nodes.values():
        kinds[node.kind] = kinds.get(node.kind, 0) + 1
    depth: dict[str, int] = {}
    for node_id in graph.nodes:
        depth.setdefault(node_id, 1)
    changed = True
    while changed:
        changed = False
        for edge in graph.edges:
            if depth[edge.src.node] + 1 > depth.get(edge.dst.node, 1):
                depth[edge.dst.node] = depth[edge.src.node] + 1
                changed = True
    return {
        "node_count": len(graph.nodes),
        "kinds": dict(sorted(kinds.items())),
        "depth": max(depth.values()) if depth else 0,
        "edge_count": len(graph.edges),
        "max_loop_iterations": graph.max_loop_iterations,
    }


def _eval_report(
    genome: TopologyGenome,
    *,
    track: str,
    manifest: dict[str, Any],
    gate: GateReport | None,
    diagnostics: tuple[Diagnostic, ...],
) -> str:
    structure = _structure(genome.graph)
    checks = manifest.get("checks", [])
    gate_rows = (
        "\n".join(
            f"| {check['name']} | {check['status']} | `{check['evidence']}` "
            f"| {check.get('detail', '')} |"
            for check in checks
        )
        or "| (gate 미실행) | skip | — | `--no-gate`로 방출됨 |"
    )
    warnings = [d for d in diagnostics if d.severity == "warning"]
    warning_rows = "\n".join(f"- {d.code}: {d.message}" for d in warnings) or "- 없음"
    lineage = ", ".join(genome.lineage.operators) or "-"
    bundles = manifest.get("bundled_tools", [])
    bundle_row = (
        ", ".join(
            f"{bundle['name']} (`{bundle['module']}`, 데이터 {bundle['records']:,}건)"
            for bundle in bundles
        )
        or "없음 (내장 툴만)"
    )
    return f"""# EVAL_REPORT — {genome.genome_id or genome.content_hash()} (track {track})

> 이 리포트는 방출 시점의 **증거 요약**이다. `provider_mode="fixture"` 수치는 구조 검증이며
> 성능 주장이 아니다 (AGENTS §6.1, SPEC §7.5). 실측(T2) 없이 정확도·지연·비용을 주장하지 않는다.

## 1. 요약

| 항목 | 값 | 근거 |
|---|---|---|
| genome_id | `{genome.genome_id or genome.content_hash()}` | `artifacts/genome.json` |
| genome_hash | `{genome.content_hash()}` | `artifacts/genome.json` |
| 노드 수 | {structure["node_count"]} | `artifacts/genome.json` |
| 엣지 수 | {structure["edge_count"]} | `artifacts/genome.json` |
| 깊이 | {structure["depth"]} | `artifacts/genome.json` |
| provider_mode | `fixture` (게이트 계약 3건) | `artifacts/gate/contract.jsonl` |
| emit_verified | `{str(manifest["emit_verified"]).lower()}` | `artifacts/emission_manifest.json` |
| pass_rate / p95 / cost | **측정하지 않음** — Phase 1에는 평가 실행이 없다 | — |

## 2. 비교 (시드)

Phase 1은 손으로 쓴 `seed:verified` 1개만 방출한다. 비교표는 Phase 2(진화 엔진)에서 만든다.

## 3. 파레토

해당 없음 — 아카이브·파레토는 Phase 2 범위다.

## 4. 구조

| 항목 | 값 |
|---|---|
| 노드 종류 | {structure["kinds"]} |
| 깊이 | {structure["depth"]} |
| 최대 루프 반복 | {structure["max_loop_iterations"]} |
| 계보 연산 | {lineage} |
| 모델 정책 | `{json.dumps(dict(genome.model_policy.tiers), ensure_ascii=False)}` |
| 번들 툴 | {bundle_row} |

## 5. 실패 분석 (게이트)

| 검사 | 상태 | 증거 | 비고 |
|---|---|---|---|
{gate_rows}

실패 분류(`failure_class`) 분석은 Phase 2에서 평가 트레이스와 함께 만든다.

## 6. 비용

측정하지 않았다. 단가표 기본값은 `runtime/cost.py`의 `PRICING_VERSION`을 따르며, Phase 2에서
`config/pricing.toml`이 이를 대체한다.

## 7. 한계

- `provider_mode="fixture"`는 노드 순서·배선·스키마 준수만 검증한다. 정확도 수치는 없다.
- `real-run-5`(게이트 8단계)가 `skip`이면 `emit_verified`는 `false`다 — 실측 없이 검증 완료를
  주장하지 않는다.
- 방출된 서비스는 `topoforge`를 import하지 않는다. 런타임은 복사본이며, 드리프트는
  `tests/conformance`가 양쪽 실행으로 잡는다.
- 경고: {warning_rows}

## 8. 재현

```bash
uv run python -c "from topoforge.seeds import seed_verified; print(seed_verified().genome_id)"
uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a
cd build/track_a/service && TF_PROVIDER_MODE=fixture uv run uvicorn main:app --port 8000
curl -s localhost:8000/healthz
uv run pytest            # 저장소 루트: 전체 T0 테스트
```

- code_hash: `{manifest["code_hash"]}`
- topoforge_version: `{manifest["topoforge_version"]}`
- emitted_at: `{manifest["emitted_at"]}`
"""


def emit(
    genome: TopologyGenome,
    out_dir: str | Path,
    *,
    track: str | None = None,
    verify_gate: bool = True,
    clean: bool = True,
) -> EmissionResult:
    """Emit ``genome`` into ``out_dir`` and (by default) run the emit gate."""
    track = track or "a"
    diagnostics = tuple(validate_graph(genome.graph, tools=tool_signatures(genome))) + tuple(
        preflight_diagnostics(genome)
    )
    error_codes = [d for d in diagnostics if d.severity == "error"]
    if error_codes:
        raise CompileError(
            "genome does not compile: " + "; ".join(f"{d.code}: {d.message}" for d in error_codes),
            errors=tuple(d.code for d in error_codes),
        )
    tree = generate_tree(genome, track=track)
    out_path = Path(out_dir)
    service_dir = _write_tree(tree, out_path, clean=clean)
    _format_service(service_dir)
    files = _service_files(service_dir)
    code_hash = _hash_files(files)
    artifacts_dir = out_path / "artifacts"
    (artifacts_dir / "genome.json").write_text(
        json.dumps(genome.model_dump(mode="json"), indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )

    gate = (
        run_gate(
            service_dir,
            artifacts_dir,
            input_schema=tree.graph_input.to_json_schema(),
            output_schema=tree.graph_output.to_json_schema(),
            genome_id=genome.genome_id or genome.content_hash(),
        )
        if verify_gate
        else None
    )
    manifest: dict[str, Any] = {
        "emitted_at": _now(),
        "topoforge_version": __version__,
        "track": track,
        "genome_id": genome.genome_id or genome.content_hash(),
        "genome_hash": genome.content_hash(),
        "code_hash": code_hash,
        "files": [
            {"path": path, "sha256": hashlib.sha256(files[path]).hexdigest()}
            for path in sorted(files)
        ],
        "checks": [] if gate is None else gate.as_dicts(),
        "bundled_tools": [
            {
                "name": bundle.name,
                "module": bundle.module,
                "records": bundle.records,
                "data_files": sorted(bundle.data_files),
            }
            for bundle in tree.bundles
        ],
        "emit_verified": bool(gate is not None and gate.emit_verified),
    }
    (artifacts_dir / "emission_manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    (out_path / "EVAL_REPORT.md").write_text(
        _eval_report(genome, track=track, manifest=manifest, gate=gate, diagnostics=diagnostics),
        encoding="utf-8",
    )
    (out_path / "Makefile").write_text(
        ".PHONY: install test run docker docker-run up down\n\n"
        "install:\n\tcd service && uv sync\n\n"
        "test:\n\tcd service && uv run pytest -q tests\n\n"
        "run:\n\tcd service && TF_PROVIDER_MODE=fixture uv run uvicorn main:app --port 8000\n\n"
        f"docker:\n\tcd service && docker build -t topoforge-service:"
        f"{genome.genome_id or genome.content_hash()} .\n\n"
        "docker-run:\n\tcd service && $(MAKE) docker-run\n\n"
        "up:\n\tcd service && docker compose up --build\n\n"
        "down:\n\tcd service && docker compose down\n",
        encoding="utf-8",
    )
    return EmissionResult(out_dir=out_path, manifest=manifest, gate=gate, diagnostics=diagnostics)


__all__ = ["EmissionResult", "emit"]
