"""Emit gate: prove the generated service lints, types, tests, boots and answers (SPEC §7.6).

Steps run in order and each writes its own evidence file. A skipped step is recorded as
``skip`` — never as a pass — and ``emit_verified`` is true only when every step passed.
The real-provider step is step 8 and is not optional for verification; without
``TF_ALLOW_REAL=1`` plus ``TF_API_KEY`` it is skipped and verification stays false.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..runtime.provider import synthesize

_COMMAND_TIMEOUT_S = 300
_BOOT_BUDGET_S = 5.0
_CACHE_DIRS = ("__pycache__", ".ruff_cache", ".pytest_cache", ".mypy_cache")
_TOP_FORGE_IMPORT = re.compile(r"^\s*(?:from|import)\s+topoforge\b", re.MULTILINE)
_BANNED_FRAMEWORKS = ("langgraph", "langchain", "autogen", "crewai", "dspy")


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # pass | fail | skip
    evidence: str
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "evidence": self.evidence,
        }
        if self.detail:
            payload["detail"] = self.detail
        return payload


@dataclass(frozen=True)
class GateReport:
    checks: tuple[CheckResult, ...]

    @property
    def emit_verified(self) -> bool:
        return bool(self.checks) and all(check.status == "pass" for check in self.checks)

    def as_dicts(self) -> list[dict[str, Any]]:
        return [check.as_dict() for check in self.checks]


def _run(
    name: str,
    command: list[str],
    *,
    cwd: Path,
    gate_dir: Path,
    env: dict[str, str] | None = None,
    timeout: int = _COMMAND_TIMEOUT_S,
) -> CheckResult:
    evidence = gate_dir / f"{name}.txt"
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        evidence.write_text(f"$ {' '.join(command)}\nTIMEOUT after {timeout}s\n{exc}\n")
        return CheckResult(name=name, status="fail", evidence=str(evidence), detail="timeout")
    output = f"$ {' '.join(command)}\n{completed.stdout}{completed.stderr}"
    evidence.write_text(output)
    if completed.returncode == 0:
        return CheckResult(name=name, status="pass", evidence=str(evidence))
    tail = (completed.stderr or completed.stdout).strip().splitlines()[-5:]
    return CheckResult(
        name=name,
        status="fail",
        evidence=str(evidence),
        detail=f"exit {completed.returncode}: {' | '.join(tail)}",
    )


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _post_json(
    url: str, payload: dict[str, Any], timeout_s: float = 30.0
) -> tuple[int, Any, dict[str, str]]:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        url, data=body, headers={"content-type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.status, json.loads(response.read().decode()), dict(response.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            parsed: Any = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return exc.code, parsed, dict(exc.headers)


def _wait_healthz(base: str, *, timeout_s: float = _BOOT_BUDGET_S) -> tuple[bool, float]:
    started = time.perf_counter()
    deadline = started + timeout_s
    while time.perf_counter() < deadline:
        try:
            with urllib.request.urlopen(f"{base}/healthz", timeout=1.0) as response:
                if response.status == 200:
                    return True, (time.perf_counter() - started) * 1000.0
        except (urllib.error.URLError, OSError):
            time.sleep(0.05)
    return False, (time.perf_counter() - started) * 1000.0


def _start_service(
    service_dir: Path, env: dict[str, str], *, port: int, log_path: Path
) -> tuple[subprocess.Popen[str], Any]:
    log_file = log_path.open("w", encoding="utf-8")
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
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return process, log_file


def _stop(process: subprocess.Popen[str], log_file: Any) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    log_file.close()


def _service_env(service_dir: Path, *, mode: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("TF_")}
    env["PYTHONPATH"] = str(service_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TF_PROVIDER_MODE"] = mode
    for key in ("TF_BASE_URL", "TF_API_KEY", "TF_API_KEY_FILE", "TF_TIMEOUT_MS", "TF_MAX_RETRIES"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _clean_caches(service_dir: Path) -> None:
    """Drop tool caches the gate itself created: a delivered tree carries none.

    ``_service_files`` never hashes these, so neither ``code_hash`` nor verification changes;
    only the bytes left on disk do (mypy's cache alone is tens of megabytes per emit).
    """
    for name in _CACHE_DIRS:
        for path in service_dir.rglob(name):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)


def run_gate(
    service_dir: Path,
    artifacts_dir: Path,
    *,
    input_schema: dict[str, Any] | None,
    output_schema: dict[str, Any] | None,
    genome_id: str,
) -> GateReport:
    gate_dir = artifacts_dir / "gate"
    gate_dir.mkdir(parents=True, exist_ok=True)
    checks: list[CheckResult] = []
    env = _service_env(service_dir, mode="fixture")

    checks.append(
        _run(
            "ruff",
            [sys.executable, "-m", "ruff", "check", "."],
            cwd=service_dir,
            gate_dir=gate_dir,
            env=env,
        )
    )
    checks.append(
        _run(
            "ruff-format",
            [sys.executable, "-m", "ruff", "format", "--check", "."],
            cwd=service_dir,
            gate_dir=gate_dir,
            env=env,
        )
    )
    checks.append(
        _run(
            "mypy-strict",
            [sys.executable, "-m", "mypy", "--strict", "."],
            cwd=service_dir,
            gate_dir=gate_dir,
            env=env,
        )
    )
    checks.append(
        _run(
            "pytest",
            [sys.executable, "-m", "pytest", "-q", "tests"],
            cwd=service_dir,
            gate_dir=gate_dir,
            env=env,
        )
    )
    checks.append(_dependency_check(service_dir, gate_dir))

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = gate_dir / "boot.log"
    boot_evidence = gate_dir / "boot.txt"
    process, log_file = _start_service(service_dir, env, port=port, log_path=log_path)
    try:
        healthy, boot_ms = _wait_healthz(base)
        boot_evidence.write_text(
            f"GET {base}/healthz -> {'200' if healthy else 'unreachable'} in {boot_ms:.0f} ms\n"
            f"log: {log_path}\n"
        )
        checks.append(
            CheckResult(
                name="boot",
                status="pass" if healthy else "fail",
                evidence=str(boot_evidence),
                detail=f"{boot_ms:.0f} ms" if healthy else "healthz did not answer within 5 s",
            )
        )
        checks.append(_contract_check(base, gate_dir, input_schema, output_schema))
    finally:
        _stop(process, log_file)

    checks.append(_real_run_check(service_dir, gate_dir, input_schema, output_schema))
    _clean_caches(service_dir)
    return GateReport(checks=tuple(checks))


def _dependency_check(service_dir: Path, gate_dir: Path) -> CheckResult:
    evidence = gate_dir / "dependencies.txt"
    leaked = []
    for path in sorted(service_dir.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if _TOP_FORGE_IMPORT.search(text):
            leaked.append(str(path.relative_to(service_dir)))
    probe = (
        "import sys, main; "
        f"banned = [name for name in {list(_BANNED_FRAMEWORKS)!r} if name in sys.modules]; "
        "assert not banned, banned; print('import ok')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=service_dir,
        env=_service_env(service_dir, mode="fixture"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    evidence.write_text(
        f"topoforge imports: {leaked or 'none'}\n$ {probe}\n{completed.stdout}{completed.stderr}"
    )
    if leaked:
        return CheckResult(
            name="dependencies",
            status="fail",
            evidence=str(evidence),
            detail=f"topoforge imported by {leaked}",
        )
    if completed.returncode != 0:
        return CheckResult(
            name="dependencies",
            status="fail",
            evidence=str(evidence),
            detail="import probe failed",
        )
    return CheckResult(name="dependencies", status="pass", evidence=str(evidence))


def _contract_check(
    base: str,
    gate_dir: Path,
    input_schema: dict[str, Any] | None,
    output_schema: dict[str, Any] | None,
) -> CheckResult:
    evidence = gate_dir / "contract.jsonl"
    lines: list[str] = []
    ok = True
    payload = synthesize(input_schema, seed=3)
    body = payload if isinstance(payload, dict) else {}
    for index in range(3):
        status, response, headers = _post_json(
            f"{base}/v1/run", {"input": body, "trace_id": f"gate_{index}"}
        )
        trace_id = headers.get("x-trace-id") or headers.get("X-Trace-Id")
        valid = (
            status == 200
            and isinstance(response, dict)
            and "output" in response
            and "trace" in response
            and "metrics" in response
            and bool(trace_id)
        )
        if isinstance(response, dict) and output_schema is not None:
            from ..runtime.validate import validate_instance

            valid = valid and validate_instance(output_schema, response.get("output")).ok
        lines.append(
            json.dumps(
                {"run": index, "status": status, "x-trace-id": trace_id, "valid": valid},
                ensure_ascii=False,
            )
        )
        ok = ok and valid
    evidence.write_text("\n".join(lines) + "\n")
    return CheckResult(
        name="contract-3",
        status="pass" if ok else "fail",
        evidence=str(evidence),
        detail="" if ok else "a /v1/run response was missing output/trace/metrics or x-trace-id",
    )


def _real_run_check(
    service_dir: Path,
    gate_dir: Path,
    input_schema: dict[str, Any] | None,
    output_schema: dict[str, Any] | None,
) -> CheckResult:
    evidence = gate_dir / "real_run.jsonl"
    if os.environ.get("TF_ALLOW_REAL") != "1":
        evidence.write_text("skip: TF_ALLOW_REAL is not 1\n")
        return CheckResult(
            name="real-run-5",
            status="skip",
            evidence=str(evidence),
            detail="real provider run requires TF_ALLOW_REAL=1",
        )
    if not (
        os.environ.get("TF_API_KEY")
        or os.environ.get("TF_API_KEY_FILE")
        or os.environ.get("OPENAI_API_KEY")
    ):
        evidence.write_text("skip: TF_API_KEY is not set\n")
        return CheckResult(
            name="real-run-5",
            status="skip",
            evidence=str(evidence),
            detail="real provider run requires TF_API_KEY",
        )
    env = _service_env(service_dir, mode="real")
    if "OPENAI_API_KEY" in os.environ and "TF_API_KEY" not in env:
        env["TF_API_KEY"] = os.environ["OPENAI_API_KEY"]
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = gate_dir / "real_run.log"
    process, log_file = _start_service(service_dir, env, port=port, log_path=log_path)
    try:
        healthy, _ = _wait_healthz(base, timeout_s=30.0)
        if not healthy:
            evidence.write_text(f"service did not boot with the real provider; log: {log_path}\n")
            return CheckResult(
                name="real-run-5",
                status="fail",
                evidence=str(evidence),
                detail="service did not boot in real mode",
            )
        payload = synthesize(input_schema, seed=5)
        body = payload if isinstance(payload, dict) else {}
        lines: list[str] = []
        ok = True
        for index in range(5):
            status, response, headers = _post_json(
                f"{base}/v1/run", {"input": body, "trace_id": f"real_{index}"}, timeout_s=120.0
            )
            schema_ok = True
            if isinstance(response, dict) and output_schema is not None:
                from ..runtime.validate import validate_instance

                schema_ok = validate_instance(output_schema, response.get("output")).ok
            ok = ok and status == 200 and schema_ok
            lines.append(
                json.dumps(
                    {
                        "run": index,
                        "status": status,
                        "schema_ok": schema_ok,
                        "x-trace-id": headers.get("x-trace-id"),
                    },
                    ensure_ascii=False,
                )
            )
        evidence.write_text("\n".join(lines) + "\n")
    finally:
        _stop(process, log_file)
    return CheckResult(
        name="real-run-5",
        status="pass" if ok else "fail",
        evidence=str(evidence),
        detail="" if ok else "at least one real run failed or violated the output schema",
    )


__all__ = ["CheckResult", "GateReport", "run_gate"]
