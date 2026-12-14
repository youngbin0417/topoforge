"""TopoForge CLI: ``validate``, ``emit``, ``serve`` (SPEC §9.2).

Exit codes are part of the contract: 0 ok, 1 invalid genome, 3 emit gate failed. Every
command supports ``--json`` for scripts and CI.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from . import __version__
from .emitter import emit
from .errors import CompileError, EmitError
from .ir import Diagnostic, TopologyGenome, validate_graph
from .ir.types import ANY

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Evolve typed agent workflows and emit them as standalone services.",
)

_DEFAULT_OUT = Path("build/track_a")
_DEFAULT_SERVICE = Path("build/track_a/service")
_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000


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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
