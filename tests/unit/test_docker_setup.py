"""Docker setup: what the image carries, and how an endpoint reaches it (SPEC §7.4, D-1)."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

from topoforge.emitter.codegen import GeneratedTree, generate_tree
from topoforge.seeds import seed_by_name, seed_verified

_ROOT = Path(__file__).resolve().parents[2]
_TF_VARIABLES = (
    "TF_PROVIDER_MODE",
    "TF_BASE_URL",
    "TF_API_KEY",
    "TF_API_KEY_FILE",
    "TF_TIMEOUT_MS",
    "TF_HOST",
    "TF_PORT",
)


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _write_tree(tree: GeneratedTree, out: Path) -> Path:
    for relative, content in tree.files.items():
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for relative, blob in tree.data.items():
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
    return out / "service"


def test_dockerignore_keeps_the_bundled_corpus_and_drops_tests(tmp_path: Path) -> None:
    checker = _load_module(_ROOT / "scripts" / "check_docker_context.py", "check_docker_context")
    service = _write_tree(generate_tree(seed_by_name("b", "seed:search"), track="b"), tmp_path)
    (service / ".env").write_text("TF_API_KEY=not-a-real-key\n", encoding="utf-8")

    files = checker.context_files(service, checker.read_patterns(service))

    assert files["tools/runbook_search.py"] > 0
    assert files["tools/data/runbooks.jsonl.gz"] > 0
    assert "main.py" in files and "runtime/server.py" in files
    assert not [path for path in files if path.startswith("tests/")]
    assert ".env" not in files


def test_docker_context_check_passes_for_both_tracks(tmp_path: Path) -> None:
    checker = _load_module(_ROOT / "scripts" / "check_docker_context.py", "check_docker_context")
    for track, genome in (("a", seed_verified()), ("b", seed_by_name("b", "seed:search"))):
        service = _write_tree(generate_tree(genome, track=track), tmp_path / track)
        assert checker.main(["check", str(service)]) == 0


def test_docker_context_check_catches_a_dropped_tool_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checker = _load_module(_ROOT / "scripts" / "check_docker_context.py", "check_docker_context")
    service = _write_tree(generate_tree(seed_by_name("b", "seed:search"), track="b"), tmp_path)
    ignore = service / ".dockerignore"
    ignore.write_text(ignore.read_text(encoding="utf-8") + "tools/\n", encoding="utf-8")

    assert checker.main(["check", str(service)]) == 1
    assert "tools/data/runbooks.jsonl.gz" in capsys.readouterr().out


def test_dockerfile_drops_root_and_probes_healthz(tmp_path: Path) -> None:
    service = _write_tree(generate_tree(seed_verified(), track="a"), tmp_path)
    text = (service / "Dockerfile").read_text(encoding="utf-8")

    assert text.count("\nFROM ") == 2
    assert " AS builder" in text and " AS runtime" in text
    assert "USER app" in text
    assert "--uid 10001" in text
    assert "HEALTHCHECK" in text and "/healthz" in text
    assert "uv sync --no-dev" in text
    assert 'CMD ["python", "main.py"]' in text
    assert "TF_API_KEY=" not in text


def test_compose_and_env_example_carry_the_endpoint(tmp_path: Path) -> None:
    service = _write_tree(generate_tree(seed_verified(), track="a"), tmp_path)

    compose = (service / "docker-compose.yml").read_text(encoding="utf-8")
    for variable in ("TF_PROVIDER_MODE", "TF_BASE_URL", "TF_API_KEY", "TF_API_KEY_FILE"):
        assert variable in compose
    assert "${TF_PORT:-8000}:${TF_PORT:-8000}" in compose

    example = (service / ".env.example").read_text(encoding="utf-8")
    assert "TF_PROVIDER_MODE=fixture" in example
    assert "TF_BASE_URL=" in example
    assert "TF_API_KEY_FILE=" in example


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> ModuleType:
    tree = generate_tree(seed_verified(), track="a")
    path = tmp_path / f"config_{name}.py"
    path.write_text(tree.files["service/config.py"], encoding="utf-8")
    for variable in _TF_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    return _load_module(path, f"emitted_config_{name}")


def test_emitted_config_takes_the_key_from_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _settings(tmp_path, monkeypatch, "env")
    monkeypatch.setenv("TF_PROVIDER_MODE", "real")
    monkeypatch.setenv("TF_BASE_URL", "https://gateway.internal/openai/v1")
    monkeypatch.setenv("TF_API_KEY", "sk-from-env")

    settings = config.load_settings()

    assert settings.provider_mode == "real"
    assert settings.base_url == "https://gateway.internal/openai/v1"
    assert settings.api_key == "sk-from-env"
    assert settings.api_key_source == "env"


def test_emitted_config_reads_a_mounted_key_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _settings(tmp_path, monkeypatch, "file")
    secret = tmp_path / "tf_api_key"
    secret.write_text("sk-from-file\n", encoding="utf-8")
    monkeypatch.setenv("TF_API_KEY_FILE", str(secret))

    settings = config.load_settings()
    assert settings.api_key == "sk-from-file"
    assert settings.api_key_source == "file"

    monkeypatch.setenv("TF_API_KEY", "sk-from-env")
    assert config.load_settings().api_key_source == "env"


def test_emitted_config_without_a_key_reports_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _settings(tmp_path, monkeypatch, "none")
    monkeypatch.setenv("TF_API_KEY_FILE", str(tmp_path / "missing"))

    settings = config.load_settings()
    assert settings.api_key is None
    assert settings.api_key_source == "file-unreadable"
    assert settings.port == 8000
    assert settings.host == "0.0.0.0"


def test_emitted_config_reads_the_container_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _settings(tmp_path, monkeypatch, "port")
    monkeypatch.setenv("TF_PORT", "9000")
    monkeypatch.setenv("TF_HOST", "127.0.0.1")

    settings = config.load_settings()
    assert (settings.host, settings.port) == ("127.0.0.1", 9000)
    assert settings.timeout_ms > 0
    assert os.environ["TF_PORT"] == "9000"
