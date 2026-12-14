"""Check what ``docker build`` would carry, without a Docker daemon.

The image only ever sees the *build context*: the emitted service directory minus whatever
``.dockerignore`` excludes. A bundled tool dropped by an ignore pattern, a key left in the tree,
or a Dockerfile that forgot ``USER``/``HEALTHCHECK`` would otherwise only show up after a real
build. This script applies the ignore rules itself, lists the context, and reads the Dockerfile,
compose file and env example against the same requirements.

    python scripts/check_docker_context.py build/track_a/service
    python scripts/check_docker_context.py build/track_b/service   # bundled runbook corpus

Exit 0 means every check passed; 1 means at least one failed, and each failure names its file.
"""

from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path

REQUIRED = (
    "pyproject.toml",
    "main.py",
    "config.py",
    "genome.py",
    "graph.py",
    "nodes.py",
    "schemas.py",
    ".env.example",
    "runtime/__init__.py",
    "runtime/executor.py",
    "runtime/provider.py",
    "runtime/server.py",
    "runtime/tools.py",
)

# Directory names that must never reach an image (SPEC §7.4 keeps tests/ and artifacts/ out).
FORBIDDEN_DIRS = {
    "tests",
    "artifacts",
    "__pycache__",
    ".venv",
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".pem", ".key")
FORBIDDEN_NAMES = {".env"}

_TOP_FORGE_IMPORT = re.compile(r"^\s*(?:from|import)\s+topoforge\b", re.MULTILINE)
_API_KEY_LITERAL = re.compile(r"TF_API_KEY=[^\s\"']")


def _matches(relative: str, pattern: str) -> bool:
    """One ``.dockerignore`` line against a context-relative path, with docker's matching."""
    parts = relative.split("/")
    pattern_parts = [part for part in pattern.rstrip("/").split("/") if part]
    if not pattern_parts:
        return False
    if len(pattern_parts) == 1:
        return any(fnmatch.fnmatch(part, pattern_parts[0]) for part in parts)
    window = len(pattern_parts)
    for start in range(len(parts) - window + 1):
        if all(
            fnmatch.fnmatch(parts[start + index], pattern_parts[index]) for index in range(window)
        ):
            return True
    return fnmatch.fnmatch(relative, pattern)


def ignored(relative: str, patterns: list[str]) -> bool:
    """Docker semantics: the last matching line wins, and a ``!`` line re-includes."""
    result = False
    for pattern in patterns:
        line = pattern.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        body = line[1:] if negate else line
        if _matches(relative, body):
            result = not negate
    return result


def read_patterns(service_dir: Path) -> list[str]:
    ignore_file = service_dir / ".dockerignore"
    if not ignore_file.is_file():
        return []
    return ignore_file.read_text(encoding="utf-8").splitlines()


def context_files(service_dir: Path, patterns: list[str]) -> dict[str, int]:
    """Context-relative path → byte size, for every file a ``docker build`` would send."""
    files: dict[str, int] = {}
    for path in sorted(service_dir.rglob("*")):
        relative = path.relative_to(service_dir).as_posix()
        if ignored(relative, patterns):
            continue
        if path.is_file():
            files[relative] = path.stat().st_size
    return files


def _manifest_data_files(service_dir: Path) -> list[str]:
    """``bundled_tools[].data_files`` from the sibling emission manifest, as service paths."""
    manifest = service_dir.parent / "artifacts" / "emission_manifest.json"
    if not manifest.is_file():
        return []
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    wanted: list[str] = []
    for bundle in payload.get("bundled_tools", []):
        for data_file in bundle.get("data_files", []):
            wanted.append(data_file.split("service/", 1)[-1])
    return wanted


def check_context(service_dir: Path) -> list[str]:
    patterns = read_patterns(service_dir)
    files = context_files(service_dir, patterns)
    failures: list[str] = []

    if not patterns:
        failures.append(".dockerignore is missing: nothing keeps tests/ or .env out of the context")

    for required in REQUIRED:
        if required not in files:
            failures.append(f"Dockerfile context is missing {required}")

    for relative in files:
        parts = set(relative.split("/")[:-1])
        name = relative.rsplit("/", 1)[-1]
        if parts & FORBIDDEN_DIRS:
            failures.append(f"forbidden directory in context: {relative}")
        if name in FORBIDDEN_NAMES or name.endswith(FORBIDDEN_SUFFIXES):
            failures.append(f"forbidden file in context: {relative}")
        elif relative.endswith(".py"):
            source = (service_dir / relative).read_text(encoding="utf-8")
            if _TOP_FORGE_IMPORT.search(source):
                failures.append(f"emitted file imports the engine: {relative}")

    # A bundled tool's code and corpus have to survive the ignore rules: that is the whole
    # point of carrying them in the tree (SPEC §7.1, N-15).
    if (service_dir / "tools").is_dir():
        for required in ("tools/__init__.py", "tools/runbook_search.py"):
            if required not in files:
                failures.append(f"bundled tool code is not in the context: {required}")
        for data_file in _manifest_data_files(service_dir) or ["tools/data/runbooks.jsonl.gz"]:
            if data_file not in files:
                failures.append(f"bundled tool data is not in the context: {data_file}")
            elif files[data_file] == 0:
                failures.append(f"bundled tool data is empty: {data_file}")

    return failures


def check_dockerfile(service_dir: Path) -> list[str]:
    dockerfile = service_dir / "Dockerfile"
    if not dockerfile.is_file():
        return ["Dockerfile is missing"]
    text = dockerfile.read_text(encoding="utf-8")
    failures: list[str] = []

    stages = re.findall(r"^FROM\s+\S+", text, re.MULTILINE)
    if len(stages) < 2:
        failures.append("Dockerfile is not multi-stage (SPEC §7.4)")
    users = re.findall(r"^USER\s+(\S+)", text, re.MULTILINE)
    if not users:
        failures.append("Dockerfile never drops root: no USER line")
    elif users[-1] == "root":
        failures.append("Dockerfile's final stage runs as root")
    if "10001" not in text:
        failures.append("Dockerfile does not use the pinned uid 10001")
    if not re.search(r"^HEALTHCHECK\b", text, re.MULTILINE):
        failures.append("Dockerfile has no HEALTHCHECK")
    elif "/healthz" not in text:
        failures.append("Dockerfile HEALTHCHECK does not probe /healthz")
    if not re.search(r"^EXPOSE\s", text, re.MULTILINE):
        failures.append("Dockerfile does not EXPOSE a port")
    sync = re.search(r"^RUN\s+uv sync(.*)$", text, re.MULTILINE)
    if sync is None:
        failures.append("Dockerfile does not install dependencies with uv sync")
    elif "--no-dev" not in sync.group(1):
        failures.append("Dockerfile's uv sync installs dev dependencies")
    if _API_KEY_LITERAL.search(text):
        failures.append("Dockerfile bakes an API key into a layer")
    if "TF_BASE_URL=" in text or "TF_API_KEY=" in text:
        failures.append("Dockerfile pins an endpoint or key in ENV")
    return failures


def check_compose(service_dir: Path) -> list[str]:
    compose = service_dir / "docker-compose.yml"
    if not compose.is_file():
        return ["docker-compose.yml is missing"]
    text = compose.read_text(encoding="utf-8")
    failures: list[str] = []
    for variable in ("TF_PROVIDER_MODE", "TF_BASE_URL", "TF_API_KEY", "TF_API_KEY_FILE", "TF_PORT"):
        if variable not in text:
            failures.append(f"docker-compose.yml does not forward {variable}")
    if "build:" not in text:
        failures.append("docker-compose.yml does not build the local context")
    if "ports:" not in text:
        failures.append("docker-compose.yml publishes no port")
    if "TF_API_KEY:" in text and "TF_API_KEY_FILE" not in text:
        failures.append("docker-compose.yml offers no way to keep the key out of the environment")
    return failures


def check_env_example(service_dir: Path) -> list[str]:
    example = service_dir / ".env.example"
    if not example.is_file():
        return [".env.example is missing"]
    text = example.read_text(encoding="utf-8")
    failures = [
        f".env.example does not name {variable}"
        for variable in ("TF_PROVIDER_MODE", "TF_BASE_URL", "TF_API_KEY", "TF_API_KEY_FILE")
        if f"{variable}=" not in text
    ]
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        if re.search(r"TF_API_KEY=\S", line):
            failures.append(f".env.example carries an API key value: {line.strip()}")
    return failures


def main(argv: list[str]) -> int:
    service_dir = Path(argv[1] if len(argv) > 1 else "build/track_a/service")
    if not service_dir.is_dir():
        print(f"no such service tree: {service_dir}", file=sys.stderr)
        return 1

    patterns = read_patterns(service_dir)
    files = context_files(service_dir, patterns)
    failures = check_context(service_dir) + check_dockerfile(service_dir)
    failures += check_compose(service_dir) + check_env_example(service_dir)

    total = sum(files.values())
    print(f"context {service_dir.as_posix()}: {len(files)} files, {total / 1024:.1f} KiB")
    for relative in sorted(files):
        print(f"  {files[relative]:>9,d}  {relative}")
    if failures:
        print(f"\n{len(failures)} problem(s):")
        for failure in failures:
            print(f"  FAIL {failure}")
        return 1
    print("\nok: context, Dockerfile, compose file and env example all pass")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
