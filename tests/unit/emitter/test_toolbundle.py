"""Tool bundling: the emitted service carries its tools' code and data (SPEC §7.1, N-15).

The point of these tests is not that files exist but that the emitted searcher answers exactly
like the benchmark's: if the two ever disagree, a delivered Track B service would rank runbooks
the scorer does not expect.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from topoforge.benchmarks.track_b.runbooks import search_runbook
from topoforge.emitter.codegen import generate_tree
from topoforge.emitter.emitter import emit
from topoforge.emitter.toolbundle import (
    BUNDLE_BUILDERS,
    BUNDLED_TOOL_SIGNATURES,
    bundled_tools_for,
    implemented_tool_names,
    tool_signatures,
)
from topoforge.evolution.tracks import setup_for
from topoforge.seeds import seed_b_search, seed_verified

TOP_FORGE_IMPORT = re.compile(r"^\s*(?:from|import)\s+topoforge\b", re.MULTILINE)

QUERIES = (
    "checkout-api disk full no space left on device",
    "payments-api oom killed out of memory",
    "identity-gateway certificate tls handshake expired x509",
    "search-api latency p99 slow upstream timeout",
    "svc-0042 queue backlog consumer lag partitions",
    "notification-worker 429 rate limit retry",
    "nothing matches these words",
    "",
)


def test_bundle_signature_table_matches_the_bundle_builders() -> None:
    assert set(BUNDLED_TOOL_SIGNATURES) == set(BUNDLE_BUILDERS)


def test_bundle_signature_matches_the_track_wiring() -> None:
    assert BUNDLED_TOOL_SIGNATURES["runbook_search"] == setup_for("b").tool_types["runbook_search"]


def test_track_b_seed_needs_the_runbook_bundle_and_track_a_needs_none() -> None:
    assert [bundle.name for bundle in bundled_tools_for(seed_b_search())] == ["runbook_search"]
    assert bundled_tools_for(seed_verified()) == ()


def test_implemented_tools_cover_builtins_and_bundles() -> None:
    assert set(implemented_tool_names()) >= {"echo", "word_count", "runbook_search"}


def test_tool_signatures_resolve_the_tools_the_genome_names() -> None:
    genome = seed_b_search()
    assert tool_signatures(genome) == {
        "runbook_search": setup_for("b").tool_types["runbook_search"]
    }
    assert tool_signatures(seed_verified()) == {}


def test_track_a_tree_carries_no_tools_package() -> None:
    tree = generate_tree(seed_verified(), track="a")
    assert [path for path in tree.paths() if path.startswith("service/tools/")] == []
    assert tree.data == {}
    assert tree.bundles == ()


def test_track_b_tree_carries_the_tool_code_registry_and_data() -> None:
    tree = generate_tree(seed_b_search(), track="b")
    assert "service/tools/__init__.py" in tree.files
    assert "service/tools/runbook_search.py" in tree.files
    assert "service/tests/test_tools.py" in tree.files
    assert "service/tools/data/runbooks.jsonl.gz" in tree.data
    registry = tree.files["service/tools/__init__.py"]
    assert 'registry.register("runbook_search", _runbook_search)' in registry
    for content in tree.files.values():
        assert not TOP_FORGE_IMPORT.search(content)


def test_bundle_bytes_are_identical_across_generations() -> None:
    first = generate_tree(seed_b_search(), track="b")
    second = generate_tree(seed_b_search(), track="b")
    assert first.data == second.data
    assert (
        first.files["service/tools/runbook_search.py"]
        == (second.files["service/tools/runbook_search.py"])
    )


def test_emit_records_the_bundle_in_the_manifest(tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = emit(seed_b_search(), out, track="b", verify_gate=False)
    assert result.manifest["bundled_tools"] == [
        {
            "name": "runbook_search",
            "module": "tools/runbook_search.py",
            "records": 12_000,
            "data_files": ["service/tools/data/runbooks.jsonl.gz"],
        }
    ]
    assert (out / "service" / "tools" / "data" / "runbooks.jsonl.gz").is_file()
    report = (out / "EVAL_REPORT.md").read_text(encoding="utf-8")
    assert "runbook_search" in report
    assert "12,000" in report


def test_emitted_search_ranks_exactly_like_the_benchmark(tmp_path: Path) -> None:
    out = tmp_path / "out"
    emit(seed_b_search(), out, track="b", verify_gate=False)
    service = out / "service"
    script = (
        "import json, sys\n"
        "from tools.runbook_search import search_runbook\n"
        "print(json.dumps([search_runbook(query) for query in json.loads(sys.argv[1])]))\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("TF_")}
    env["PYTHONPATH"] = str(service)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", script, json.dumps(list(QUERIES))],
        cwd=service,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == [search_runbook(query) for query in QUERIES]
