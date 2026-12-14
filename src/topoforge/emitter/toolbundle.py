"""Bundle the tools a genome names into the emitted tree (SPEC §7.1, AGENTS N-15).

A ``tool`` node only names its tool. Built-ins (``echo``, ``word_count``) already travel with
the copied ``runtime/``; every other tool has to arrive with its own code and data, otherwise
the delivered service would have to ask the engine to answer.

The runbook bundle is built from the same source the Track B benchmark scores against —
``benchmarks.track_b.runbooks.build_corpus`` — so the emitted searcher and the scorer cannot
disagree about which runbook an alert maps to. Reading that corpus is not a reimplementation
of scoring: the searcher written here is a generic BM25 walk over the bundled documents.

Nothing in this module runs a service or touches a provider; it returns files.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ..benchmarks.track_b.runbooks import build_corpus
from ..ir import ToolNode, TopologyGenome, TopoType
from ..ir.types import ANY, STRING
from ..runtime.tools import BUILTIN_TOOL_NAMES

_TEMPLATES = Path(__file__).with_name("templates")


@dataclass(frozen=True)
class BundledTool:
    """One tool's code and data, ready to be written under ``service/<module>``."""

    name: str
    module: str  # path under service/, e.g. ``tools/runbook_search.py``
    entry: str  # function the generated registry registers
    signature: tuple[TopoType, TopoType]  # (input, output) types the IR validates against
    template: str  # Jinja template that renders ``module``
    records: int = 0  # bundled data rows, 0 when the tool needs no data
    data_files: Mapping[str, bytes] = field(default_factory=dict)


def _runbook_search_bundle() -> BundledTool:
    """The Track B corpus, gzipped into the tree, plus the searcher that reads it."""
    documents = build_corpus()
    payload = "".join(
        json.dumps(
            {"runbook_id": doc.runbook_id, "title": doc.title, "body": doc.body},
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n"
        for doc in documents
    )
    # mtime=0 keeps the archive byte-identical across emits, so ``code_hash`` stays stable.
    return BundledTool(
        name="runbook_search",
        module="tools/runbook_search.py",
        entry="runbook_search",
        signature=(STRING, ANY),
        template="tools/runbook_search.py.j2",
        records=len(documents),
        data_files={
            "service/tools/data/runbooks.jsonl.gz": gzip.compress(payload.encode("utf-8"), mtime=0)
        },
    )


BUNDLE_BUILDERS: dict[str, Callable[[], BundledTool]] = {"runbook_search": _runbook_search_bundle}

# Signatures are table data, not a by-product of building a bundle: the IR check (V-09) and
# the mutator's tool typing need them without paying for a corpus build.
BUNDLED_TOOL_SIGNATURES: dict[str, tuple[TopoType, TopoType]] = {"runbook_search": (STRING, ANY)}


def implemented_tool_names() -> tuple[str, ...]:
    """Every tool name an emitted service can resolve: the built-ins plus the bundles."""
    return tuple(sorted({*BUILTIN_TOOL_NAMES, *BUNDLE_BUILDERS}))


def missing_tool_names(genome: TopologyGenome) -> list[str]:
    """Tools this genome calls that neither ``runtime/`` nor a bundle can supply."""
    return [
        node.tool.name
        for node in genome.graph.nodes.values()
        if isinstance(node, ToolNode) and node.tool.name not in implemented_tool_names()
    ]


def tool_signatures(genome: TopologyGenome) -> dict[str, tuple[TopoType, TopoType]]:
    """Signatures for the tools this genome names, so ``validate_graph`` can resolve V-09."""
    names = {node.tool.name for node in genome.graph.nodes.values() if isinstance(node, ToolNode)}
    signatures: dict[str, tuple[TopoType, TopoType]] = {}
    for name in sorted(names):
        if name in BUNDLED_TOOL_SIGNATURES:
            signatures[name] = BUNDLED_TOOL_SIGNATURES[name]
        elif name in BUILTIN_TOOL_NAMES:
            signatures[name] = (ANY, ANY)
        # Unknown names stay unresolved on purpose: V-09 reports them as an error.
    return signatures


def bundled_tools_for(genome: TopologyGenome) -> tuple[BundledTool, ...]:
    """The bundles this genome actually needs, in tool-name order."""
    names = {
        node.tool.name
        for node in genome.graph.nodes.values()
        if isinstance(node, ToolNode) and node.tool.name in BUNDLE_BUILDERS
    }
    return tuple(BUNDLE_BUILDERS[name]() for name in sorted(names))


def _environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES)),
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
    )


def _render_registry_module(bundles: tuple[BundledTool, ...]) -> str:
    imports = "\n".join(
        f"from .{Path(bundle.module).stem} import {bundle.entry} as _{bundle.entry}"
        for bundle in bundles
    )
    registrations = "\n".join(
        f'    registry.register("{bundle.name}", _{bundle.entry})' for bundle in bundles
    )
    return f'''"""Tool implementations this service carries (generated by TopoForge).

A genome names its tools; the code and data for them are part of the delivery, so the
service answers without importing the engine and without a network call.
"""

from __future__ import annotations

from runtime.tools import ToolRegistry, builtin_tools

{imports}


def build_tool_registry() -> ToolRegistry:
    """The built-ins plus every tool this genome calls."""
    registry = builtin_tools()
{registrations}
    return registry
'''


def _render_tool_test(bundles: tuple[BundledTool, ...]) -> str:
    checks = "\n\n".join(
        f"def test_{bundle.name}_is_registered() -> None:\n"
        f'    assert "{bundle.name}" in build_tool_registry().names()\n'
        for bundle in bundles
    )
    return f'''"""The bundled tools answer from their own data: no engine import, no network."""

from __future__ import annotations

from tools import build_tool_registry
from tools.runbook_search import search_runbook


{checks}


def test_search_finds_the_runbook_named_by_the_signal() -> None:
    result = search_runbook("checkout-api disk full no space left on device")
    matches = result["matches"]
    assert matches
    assert matches[0]["title"].startswith("checkout-api")
    assert matches[0]["runbook_id"].startswith("rb-0000-")
    assert matches[0]["score"] > 0
    assert matches[0]["snippet"]


def test_search_is_deterministic() -> None:
    query = "payments-api oom killed out of memory"
    assert search_runbook(query) == search_runbook(query)


def test_search_without_terms_returns_nothing() -> None:
    assert search_runbook("") == {{"matches": []}}
'''


def render_tool_files(bundles: tuple[BundledTool, ...]) -> dict[str, str]:
    """Generated text files for the bundles (data blobs travel separately as bytes)."""
    if not bundles:
        return {}
    environment = _environment()
    files: dict[str, str] = {"service/tools/__init__.py": _render_registry_module(bundles)}
    for bundle in bundles:
        template = environment.get_template(bundle.template)
        files[f"service/{bundle.module}"] = template.render(
            tool_name=bundle.name, records=bundle.records
        )
    files["service/tests/test_tools.py"] = _render_tool_test(bundles)
    return files


__all__ = [
    "BUNDLED_TOOL_SIGNATURES",
    "BUNDLE_BUILDERS",
    "BundledTool",
    "bundled_tools_for",
    "implemented_tool_names",
    "missing_tool_names",
    "render_tool_files",
    "tool_signatures",
]
