"""Shared fixtures: one emitted service, booted once per session, for conformance tests."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from topoforge.benchmarks.common.protocol import Item
from topoforge.emitter import emit
from topoforge.seeds import seed_verified


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def service_env(service_dir: Path, *, fixture_latency_ms: int = 0) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TF_")}
    env["PYTHONPATH"] = str(service_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TF_PROVIDER_MODE"] = "fixture"
    env["TF_FIXTURE_LATENCY_MS"] = str(fixture_latency_ms)
    return env


@pytest.fixture(scope="session")
def emitted_tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("emitted")
    emit(seed_verified(), out, track="a", verify_gate=False)
    return out


def _boot(service_dir: Path, *, fixture_latency_ms: int = 0) -> Iterator[str]:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=service_dir,
        env=service_env(service_dir, fixture_latency_ms=fixture_latency_ms),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.perf_counter() + 15.0
    ready = False
    while time.perf_counter() < deadline:
        try:
            response = httpx.get(f"{base}/healthz", timeout=0.5)
            if response.status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    if not ready:
        process.terminate()
        output = process.stdout.read() if process.stdout else ""
        raise RuntimeError(f"emitted service did not boot:\n{output}")
    yield base
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


@pytest.fixture(scope="session")
def emitted_service(emitted_tree: Path) -> Iterator[str]:
    yield from _boot(emitted_tree / "service")


@pytest.fixture(scope="session")
def slow_emitted_service(emitted_tree: Path) -> Iterator[str]:
    """A second instance with a fixed 200 ms fixture delay, so a deadline must trip."""
    yield from _boot(emitted_tree / "service", fixture_latency_ms=200)


# --- Phase 2: a small on-disk split and a scripted provider for evolution tests ---------------


@pytest.fixture()
def small_dataset(tmp_path: Path) -> Path:
    from tests.support import write_items

    return write_items(tmp_path / "dev.jsonl")


@pytest.fixture()
def small_items(small_dataset: Path) -> list[Item]:
    from topoforge.benchmarks.track_a.dataset import load_items

    return load_items(small_dataset)


@pytest.fixture()
def scripted(small_items: list[Item]) -> object:
    from tests.scripted import ScriptedProvider

    return ScriptedProvider(small_items)
