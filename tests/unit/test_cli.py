"""CLI contract: exit codes and machine-readable output (SPEC §9.2)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from topoforge.cli import app
from topoforge.seeds import seed_verified

runner = CliRunner()


def _write_genome(path: Path, *, broken: bool = False) -> Path:
    payload = seed_verified().model_dump(mode="json")
    if broken:
        payload["graph"]["outputs"] = {}
        payload["graph"]["nodes"]["check"]["inputs"] = {"wrong_port": {"kind": "any"}}
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_validate_accepts_the_seed(tmp_path: Path) -> None:
    genome = _write_genome(tmp_path / "seed.json")
    result = runner.invoke(app, ["validate", str(genome)])
    assert result.exit_code == 0, result.output
    assert "no diagnostics" in result.output


def test_validate_reports_codes_and_exits_1(tmp_path: Path) -> None:
    genome = _write_genome(tmp_path / "broken.json", broken=True)
    result = runner.invoke(app, ["validate", str(genome)])
    assert result.exit_code == 1
    assert "V-02" in result.output
    assert "V-12" in result.output


def test_validate_json_output(tmp_path: Path) -> None:
    import json as json_module

    genome = _write_genome(tmp_path / "broken.json", broken=True)
    result = runner.invoke(app, ["validate", str(genome), "--json"])
    assert result.exit_code == 1
    payload = json_module.loads(result.output)
    codes = {diagnostic["code"] for diagnostic in payload["diagnostics"]}
    assert {"V-02", "V-12"} <= codes
    assert payload["ok"] is False


def test_validate_missing_file_exits_1() -> None:
    result = runner.invoke(app, ["validate", "does-not-exist.json"])
    assert result.exit_code == 1
    assert "genome not found" in result.output


def test_emit_without_gate_writes_tree_and_exits_0(tmp_path: Path) -> None:
    genome = _write_genome(tmp_path / "seed.json")
    out = tmp_path / "build"
    result = runner.invoke(app, ["emit", str(genome), "--out", str(out), "--no-gate"])
    assert result.exit_code == 0, result.output
    assert (out / "service" / "graph.py").is_file()
    assert (out / "artifacts" / "emission_manifest.json").is_file()
    assert "emit_verified: false" in result.output


def test_emit_invalid_genome_exits_1(tmp_path: Path) -> None:
    genome = _write_genome(tmp_path / "broken.json", broken=True)
    result = runner.invoke(app, ["emit", str(genome), "--out", str(tmp_path / "out"), "--no-gate"])
    assert result.exit_code == 1
    assert "does not compile" in result.output


def test_emit_json_flag_prints_manifest(tmp_path: Path) -> None:
    import json as json_module

    genome = _write_genome(tmp_path / "seed.json")
    result = runner.invoke(
        app,
        ["emit", str(genome), "--out", str(tmp_path / "out"), "--no-gate", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json_module.loads(result.output)
    assert payload["genome_id"] == seed_verified().genome_id
    assert payload["emit_verified"] is False


def test_serve_rejects_a_directory_that_is_not_a_service(tmp_path: Path) -> None:
    result = runner.invoke(app, ["serve", "--service", str(tmp_path)])
    assert result.exit_code == 1
    assert "not an emitted service" in result.output


def test_version_command() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.output.strip()
