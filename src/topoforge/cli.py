"""TopoForge CLI: ``validate``, ``evolve``, ``archive``, ``pareto``, ``emit``, ``serve``.

Exit codes are part of the contract: 0 ok, 1 invalid genome, 2 budget-truncated evolve,
3 emit gate failed. Every command supports ``--json`` for scripts and CI (SPEC §9.2).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from . import __version__
from .config import RunConfig
from .emitter import emit
from .errors import CompileError, EmitError, TopoForgeError
from .evolution import EvolutionResult
from .evolution import evolve as evolve_run
from .evolution.bench import bench
from .evolution.compare_report import compare_runs
from .evolution.engine import default_provider
from .evolution.pareto_chart import Axis
from .evolution.tracks import setup_for
from .ir import Diagnostic, TopologyGenome, validate_graph
from .ir.types import ANY
from .seeds import build_seeds, seed_by_name

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Evolve typed agent workflows and emit them as standalone services.",
)

_DEFAULT_OUT = Path("build/track_a")
_DEFAULT_SERVICE = Path("build/track_a/service")
_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000
_DEFAULT_RUNS = Path("runs")


def _load(path: Path) -> TopologyGenome:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        typer.echo(f"genome not found: {path}", err=True)
        raise typer.Exit(1) from None
    except json.JSONDecodeError as exc:
        typer.echo(f"genome is not valid JSON: {exc}", err=True)
        raise typer.Exit(1) from None
    try:
        return TopologyGenome.model_validate(payload)
    except Exception as exc:  # pydantic ValidationError carries a long report; print it whole
        typer.echo(f"genome does not match schema_version 1: {exc}", err=True)
        raise typer.Exit(1) from None


def _tool_stubs(names: list[str]) -> dict[str, tuple[Any, Any]]:
    return {name: (ANY, ANY) for name in names}


def _print_diagnostics(diagnostics: list[Diagnostic]) -> None:
    if not diagnostics:
        typer.echo("no diagnostics — graph is valid")
        return
    for diagnostic in diagnostics:
        target = diagnostic.node or (" -> ".join(diagnostic.edge) if diagnostic.edge else "-")
        typer.echo(
            f"{diagnostic.severity.upper():7} {diagnostic.code}  {target}: {diagnostic.message}"
        )


@app.command()
def validate(
    genome: Annotated[Path, typer.Argument(help="Genome JSON file")],
    tools: Annotated[
        list[str] | None, typer.Option("--tool", help="Tool name (repeatable)")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Run the IR static checks and exit 1 when any error remains."""
    parsed = _load(genome)
    diagnostics = validate_graph(parsed.graph, tools=_tool_stubs(tools or []))
    errors = [diagnostic for diagnostic in diagnostics if diagnostic.severity == "error"]
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "genome_id": parsed.genome_id,
                    "diagnostics": [
                        diagnostic.model_dump(mode="json") for diagnostic in diagnostics
                    ],
                    "ok": not errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _print_diagnostics(diagnostics)
    if errors:
        raise typer.Exit(1)


@app.command()
def evolve(
    config: Annotated[
        Path | None, typer.Option("-c", "--config", help="topoforge.toml (defaults when absent)")
    ] = None,
    track: Annotated[str | None, typer.Option("--track", help="Benchmark track")] = None,
    seed: Annotated[int | None, typer.Option("--seed", help="Run seed")] = None,
    generations: Annotated[int | None, typer.Option("--generations", help="Generations")] = None,
    max_item_evals: Annotated[
        int | None, typer.Option("--max-item-evals", help="Item-evaluation budget")
    ] = None,
    provider_mode: Annotated[
        str | None, typer.Option("--provider-mode", help="fixture | replay | real")
    ] = None,
    split: Annotated[str | None, typer.Option("--split", help="Dataset split (dev)")] = None,
    out: Annotated[Path, typer.Option("--out", help="Runs directory")] = _DEFAULT_RUNS,
    run_id: Annotated[str | None, typer.Option("--run-id", help="Fixed run id (repro)")] = None,
    sandbox: Annotated[
        bool, typer.Option("--sandbox", help="Evaluate each item in a resource-limited subprocess")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Evolve a population of genomes; exit 2 when the budget cut the run short."""
    try:
        settings = (
            RunConfig.load(config) if config is not None else RunConfig.for_track(track or "a")
        )
    except KeyError as exc:
        typer.echo(f"evolve failed: {exc}", err=True)
        raise typer.Exit(1) from None
    overrides: dict[str, object] = {
        "track": track,
        "seed": seed,
        "generations": generations,
        "max_item_evals": max_item_evals,
        "provider_mode": provider_mode,
        "sandbox": sandbox or None,
    }
    settings = settings.with_run(
        **{key: value for key, value in overrides.items() if value is not None}
    )
    if split is not None:
        settings = settings.model_copy(
            update={"dataset": settings.dataset.model_copy(update={"split": split})}
        )
    try:
        result = asyncio.run(evolve_run(settings, out_root=out, run_id=run_id))
    except (
        TopoForgeError,
        NotImplementedError,
        PermissionError,
        FileNotFoundError,
        KeyError,
    ) as exc:
        typer.echo(f"evolve failed: {exc}", err=True)
        raise typer.Exit(1) from None
    _print_evolve(result, as_json=as_json)
    if result.budget_truncated:
        raise typer.Exit(2)


def _print_evolve(result: EvolutionResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "run_id": result.run_id,
                    "run_dir": str(result.run_dir),
                    "best_genome_id": result.best.genome_id,
                    "metrics": result.best_metrics.as_report_row(),
                    "archive_coverage": result.archive.coverage(),
                    "pareto_front": len(result.pareto["front"]),
                    "item_evals": result.item_evals,
                    "budget_truncated": result.budget_truncated,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    typer.echo(f"run {result.run_id} -> {result.run_dir}")
    typer.echo(f"  best {result.best.genome_id}")
    metrics = result.best_metrics
    typer.echo(
        f"  pass_rate {metrics.pass_rate:.3f}  p95 {metrics.p95_latency_ms:.1f} ms"
        f"  cost ${metrics.cost_usd_per_run:.6f}"
    )
    typer.echo(
        f"  provider_mode {metrics.provider_mode}  n_items {metrics.n_items}"
        f"  item_evals {result.item_evals}"
    )
    typer.echo(
        f"  archive {result.archive.coverage()}/{result.archive.capacity()}"
        f"  pareto {len(result.pareto['front'])}"
    )
    typer.echo(f"  budget_truncated {str(result.budget_truncated).lower()}")


def _run_dir(run: Path) -> Path:
    if (run / "manifest.json").is_file():
        return run
    nested = _DEFAULT_RUNS / run
    if (nested / "manifest.json").is_file():
        return nested
    typer.echo(f"no run artifacts at {run} or {nested}", err=True)
    raise typer.Exit(1)


@app.command()
def archive(
    action: Annotated[str, typer.Argument(help="ls")],
    run: Annotated[Path, typer.Argument(help="Run directory or run id")],
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Print the MAP-Elites grid of a run."""
    if action != "ls":
        typer.echo(f"unknown archive action '{action}' (try 'ls')", err=True)
        raise typer.Exit(1)
    payload = json.loads((_run_dir(run) / "archive" / "archive.json").read_text(encoding="utf-8"))
    if as_json:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    grid = payload["grid"]
    typer.echo(
        f"archive {payload['coverage']}/{payload['capacity']} cells"
        f"  (cost bins {grid['cost_bins']}, latency bins {grid['latency_bins']})"
    )
    for cell in payload["cells"]:
        typer.echo(
            f"  [{cell['cost_bin']},{cell['latency_bin']}] {cell['genome_id']}"
            f"  pass_rate {cell['pass_rate']:.3f}  cost ${cell['cost_usd_per_run']:.6f}"
            f"  p95 {cell['p95_latency_ms']:.1f} ms  gen {cell['generation']}"
        )


@app.command()
def pareto(
    run: Annotated[Path, typer.Argument(help="Run directory or run id")],
    objective: Annotated[str, typer.Option("--objective", help="cost | latency | balanced")] = (
        "balanced"
    ),
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Print the Pareto front of a run."""
    payload = json.loads((_run_dir(run) / "pareto.json").read_text(encoding="utf-8"))
    if as_json:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    typer.echo(
        f"pareto {len(payload['front'])} genomes  sla_satisfied"
        f" {str(payload['sla_satisfied']).lower()}  objective {objective}"
    )
    for entry in payload["front"]:
        typer.echo(
            f"  {entry['rank']}. {entry['genome_id']}  pass_rate {entry['pass_rate']:.3f}"
            f"  cost ${entry['cost_usd_per_run']:.6f}  p95 {entry['p95_latency_ms']:.1f} ms"
            f"  [{entry['provider_mode']}, n={entry['n_items']}]"
        )


def emit_command(
    genome: Annotated[Path, typer.Argument(help="Genome JSON file")],
    out: Annotated[Path, typer.Option("--out", help="Output directory")] = _DEFAULT_OUT,
    track: Annotated[str, typer.Option("--track", help="Benchmark track id")] = "a",
    no_gate: Annotated[
        bool, typer.Option("--no-gate", help="Generate without running the emit gate")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Emit a service tree and run the emit gate (exit 3 when the gate fails)."""
    parsed = _load(genome)
    try:
        result = emit(parsed, out, track=track, verify_gate=not no_gate)
    except CompileError as exc:
        typer.echo(f"genome does not compile: {exc}", err=True)
        for code in exc.errors:
            typer.echo(f"  {code}", err=True)
        raise typer.Exit(1) from None
    except EmitError as exc:
        typer.echo(f"emit failed: {exc}", err=True)
        raise typer.Exit(3) from None
    if as_json:
        typer.echo(json.dumps(result.manifest, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"emitted {result.out_dir} (code_hash {result.manifest['code_hash']})")
        for check in result.manifest["checks"]:
            typer.echo(f"  {check['status']:4} {check['name']}  {check.get('detail', '')}")
        typer.echo(f"emit_verified: {str(result.manifest['emit_verified']).lower()}")
    if no_gate:
        return
    if not result.manifest["emit_verified"]:
        raise typer.Exit(3)


def bench_command(
    track: Annotated[str, typer.Option("--track", help="Benchmark track (a | b)")] = "a",
    split: Annotated[str, typer.Option("--split", help="heldout | dev | golden")] = "heldout",
    run: Annotated[
        Path | None, typer.Option("--run", help="Run directory: bench its best genome")
    ] = None,
    genome: Annotated[
        Path | None, typer.Option("--genome", help="Genome JSON file to bench")
    ] = None,
    needle: Annotated[
        str | None, typer.Option("--seed", help="Seed name (default: every seed of the track)")
    ] = None,
    provider_mode: Annotated[
        str, typer.Option("--provider-mode", help="fixture | simulated | replay | real")
    ] = "fixture",
    concurrency: Annotated[int, typer.Option("--concurrency", help="Sequential = 1")] = 1,
    out: Annotated[Path, typer.Option("--out", help="Bench output root")] = Path("bench"),
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Measure genomes on a split and write `bench/` (the only reader of `heldout`)."""
    setup = setup_for(track)
    settings = RunConfig.for_track(track).with_run(provider_mode=provider_mode)
    genomes: list[tuple[str, TopologyGenome]] = []
    if genome is not None:
        genomes.append((genome.name, _load(genome)))
    elif run is not None:
        run_dir = _run_dir(run)
        best = run_dir / "best.genome.json"
        if not best.is_file():
            typer.echo(f"run has no best.genome.json: {run_dir}", err=True)
            raise typer.Exit(1)
        genomes.append((run_dir.name, _load(best)))
    elif needle is not None:
        genomes.append((needle, seed_by_name(track, needle)))
    else:
        genomes = [(genome.lineage.operators[0], genome) for genome in build_seeds(track)]
    provider = default_provider(settings)
    try:
        result = asyncio.run(
            bench(
                genomes,
                track=setup,
                split=split,
                provider=provider,
                out_root=out,
                concurrency=concurrency,
                deadline_ms=settings.run.deadline_ms,
            )
        )
    except (PermissionError, FileNotFoundError, KeyError) as exc:
        typer.echo(f"bench failed: {exc}", err=True)
        raise typer.Exit(1) from None
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "track": result.track,
                    "split": result.split,
                    "provider_mode": result.provider_mode,
                    "report": str(result.report_path),
                    "rows": [
                        {
                            "genome_id": row.genome_id,
                            "label": row.label,
                            "metrics": row.metrics.as_report_row(),
                            "labels": dict(row.labels),
                            "sla_ok": row.sla_ok,
                        }
                        for row in result.rows
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return
    typer.echo(f"bench track {result.track} split {result.split} ({result.provider_mode})")
    for row in result.rows:
        typer.echo(
            f"  {row.label} {row.genome_id}  pass_rate {row.metrics.pass_rate:.3f}"
            f"  p95 {row.metrics.p95_latency_ms:.1f} ms  cost ${row.metrics.cost_usd_per_run:.6f}"
            f"  [{row.metrics.provider_mode}, n={row.metrics.n_items}]  sla_ok {row.sla_ok}"
        )
    typer.echo(f"report -> {result.report_path}")


@app.command(name="bench-compare")
def bench_compare(
    run_a: Annotated[Path, typer.Argument(help="Track A run directory")],
    run_b: Annotated[Path, typer.Argument(help="Track B run directory")],
    out: Annotated[
        Path,
        typer.Option("--out", help="Output root (the default report directory is {out}/compare)"),
    ] = Path("bench"),
    report_dir: Annotated[
        Path | None, typer.Option("--report-dir", help="Where report.md and pareto.svg go")
    ] = None,
    x_axis: Annotated[
        str, typer.Option("--x-axis", help="Pareto chart x axis: cost | latency")
    ] = "cost",
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Write the Track A vs Track B comparison report and Pareto chart (AC-3.7)."""
    if x_axis not in ("cost", "latency"):
        raise typer.BadParameter("must be cost or latency", param_hint="--x-axis")
    try:
        result = compare_runs(
            _run_dir(run_a),
            _run_dir(run_b),
            out_root=out,
            report_dir=report_dir,
            x_axis=cast(Axis, x_axis),
        )
    except FileNotFoundError as exc:
        typer.echo(f"compare failed: {exc}", err=True)
        raise typer.Exit(1) from None
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "report": str(result.report_path),
                    "chart": str(result.chart_path),
                    "json": str(result.json_path),
                },
                ensure_ascii=False,
            )
        )
        return
    typer.echo(f"report -> {result.report_path}")
    typer.echo(f"chart  -> {result.chart_path}")


@app.command()
def serve(
    service: Annotated[
        Path, typer.Option("--service", help="Emitted service directory")
    ] = _DEFAULT_SERVICE,
    host: Annotated[str, typer.Option("--host", help="Bind host")] = _DEFAULT_HOST,
    port: Annotated[int, typer.Option("--port", help="Bind port")] = _DEFAULT_PORT,
) -> None:
    """Boot an emitted service with uvicorn (passes uvicorn's exit code through)."""
    if not (service / "main.py").is_file():
        typer.echo(f"not an emitted service: {service}", err=True)
        raise typer.Exit(1)
    command = [sys.executable, "-m", "uvicorn", "main:app", "--host", host, "--port", str(port)]
    raise typer.Exit(subprocess.call(command, cwd=service))


@app.command()
def version(
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output")] = False,
) -> None:
    """Print the engine version."""
    typer.echo(json.dumps({"version": __version__}) if as_json else __version__)


app.command(name="emit")(emit_command)
app.command(name="bench")(bench_command)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
