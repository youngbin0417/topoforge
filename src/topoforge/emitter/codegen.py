"""Turn one ``TopologyGenome`` into a standalone service tree (SPEC §7.1, §7.2).

Templates hold the boilerplate; Python string assembly writes the parts that must be exact
(prompts, node literals, schemas). Nothing here runs the genome — the emitter only writes
files, so a failed gate can never look like a successful emission.

The generated service does not import ``topoforge``: ``runtime/`` modules are copied from
``topoforge/runtime`` and the graph is hardcoded as Python literals.
"""

from __future__ import annotations

import json
import pprint
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .. import __version__
from ..ir import (
    Branch,
    Diagnostic,
    FanOutNode,
    Graph,
    JoinNode,
    LLMNode,
    NodeBase,
    RouterNode,
    ToolNode,
    TopologyGenome,
    TopoType,
    VerifierNode,
    VerifierRule,
)
from ..ir.schema import render_schema_module
from ..runtime import ir_bridge, spec
from ..runtime.tools import BUILTIN_TOOL_NAMES
from .toolbundle import (
    BUNDLED_TOOL_SIGNATURES,
    BundledTool,
    bundled_tools_for,
    missing_tool_names,
    render_tool_files,
)

_TEMPLATES = Path(__file__).with_name("templates")
_RUNTIME_DIR = Path(__file__).resolve().parents[1] / "runtime"
_RUNTIME_MODULES = (
    "__init__.py",
    "cost.py",
    "deadline.py",
    "executor.py",
    "openai_compat.py",
    "provider.py",
    "server.py",
    "spec.py",
    "tools.py",
    "trace.py",
    "validate.py",
)


@dataclass(frozen=True)
class GeneratedTree:
    """Relative path → file content, before formatting.

    ``files`` holds the generated sources; ``data`` holds binary assets (a bundled corpus)
    and ``bundles`` describes the tools those assets belong to.
    """

    files: dict[str, str]
    graph_input: TopoType
    graph_output: TopoType
    data: dict[str, bytes] = field(default_factory=dict)
    bundles: tuple[BundledTool, ...] = ()

    def paths(self) -> tuple[str, ...]:
        return tuple(sorted((*self.files, *self.data)))


def _camel(name: str) -> str:
    parts = [part for part in re.split(r"[^0-9A-Za-z]+", name) if part]
    return "".join(part[:1].upper() + part[1:] for part in parts) or "Node"


def _upper(name: str) -> str:
    return re.sub(r"[^0-9A-Z]", "_", name.upper())


def _literal(value: Any) -> str:
    if isinstance(value, tuple):
        inner = ", ".join(_literal(item) for item in value)
        if len(value) == 1:
            inner += ","
        return f"({inner})"
    return pprint.pformat(value, width=96, sort_dicts=False)


def _prompt_literal(text: str) -> str:
    """Emit a prompt as adjacent string literals so no generated line exceeds 100 chars."""
    lines = text.split("\n")
    chunks: list[str] = []
    for index, line in enumerate(lines):
        buffer = ""
        for word in re.findall(r"\S+\s*", line):
            if buffer and len(buffer) + len(word) > 84:
                chunks.append(buffer)
                buffer = word
            else:
                buffer += word
        if buffer:
            chunks.append(buffer)
        if index < len(lines) - 1:
            chunks.append("\n")
    if not chunks:
        return '""'
    rendered = [json.dumps(chunk, ensure_ascii=False) for chunk in chunks]
    if len(rendered) == 1 and len(rendered[0]) <= 92:
        return rendered[0]
    body = "\n    ".join(rendered)
    return f"(\n    {body}\n)"


def entry_input_type(graph: Graph) -> TopoType:
    entry = graph.nodes[graph.entry]
    return TopoType(kind="object", fields=dict(entry.inputs), required=tuple(entry.inputs))


def output_type(graph: Graph) -> TopoType:
    fields: dict[str, TopoType] = {}
    for name, ref in graph.outputs.items():
        fields[name] = graph.nodes[ref.node].outputs[ref.port]
    return TopoType(kind="object", fields=fields, required=tuple(fields))


def _schema_plan(graph: Graph) -> tuple[dict[str, TopoType], dict[str, str]]:
    """Named models plus the ``OUTPUT_SCHEMAS`` key for each port that needs a schema."""
    plan: dict[str, TopoType] = {
        "GraphInput": entry_input_type(graph),
        "GraphOutput": output_type(graph),
    }
    keys: dict[str, str] = {"GraphInput": "__input__", "GraphOutput": "__output__"}
    for node in graph.nodes.values():
        if isinstance(node, LLMNode) and node.output_schema is not None:
            name = f"{_camel(node.id)}Data"
            plan[name] = node.output_schema
            keys[name] = f"{node.id}.data"
        if isinstance(node, VerifierNode):
            name = f"{_camel(node.id)}Target"
            plan[name] = node.target_type
            keys[name] = f"{node.id}.target"
            for rule in node.rules:
                if rule.json_schema is not None:
                    rule_name = f"{_camel(node.id)}{_camel(rule.rule_id)}Rule"
                    plan[rule_name] = rule.json_schema
                    keys[rule_name] = f"{node.id}.{rule.rule_id}"
        if isinstance(node, RouterNode):
            name = f"{_camel(node.id)}Payload"
            plan[name] = node.payload_type
            keys[name] = f"{node.id}.payload"
    return plan, keys


def _prompt_constants(graph: Graph) -> list[tuple[str, str]]:
    constants: list[tuple[str, str]] = []
    for node in graph.nodes.values():
        if isinstance(node, LLMNode):
            constants.append((f"{_upper(node.id)}_PROMPT", node.system_prompt))
        if isinstance(node, VerifierNode):
            for rule in node.rules:
                if rule.kind == "rubric_llm" and rule.rubric:
                    constants.append(
                        (f"{_upper(node.id)}_{_upper(rule.rule_id)}_RUBRIC", rule.rubric)
                    )
    return constants


def _render_nodes_module(graph: Graph) -> str:
    lines = [
        '"""Prompts and per-node constants for the emitted graph.',
        "",
        "Generated by TopoForge; editing this file breaks the emission manifest.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
    ]
    constants = _prompt_constants(graph)
    if constants:
        for name, text in constants:
            lines.append(f"{name} = {_prompt_literal(text)}")
            lines.append("")
    else:
        lines.append("# This genome declares no LLM prompt or rubric.")
        lines.append("")
    return "\n".join(lines)


def _rule_literal(rule: VerifierRule, *, node_id: str) -> str:
    parts = [f"rule_id={rule.rule_id!r}", f"kind={rule.kind!r}"]
    if rule.json_schema is not None:
        parts.append(f"json_schema=OUTPUT_SCHEMAS[{f'{node_id}.{rule.rule_id}'!r}]")
    if rule.pattern is not None:
        parts.append(f"pattern={rule.pattern!r}")
    if rule.field:
        parts.append(f"field={rule.field!r}")
    if rule.minimum is not None:
        parts.append(f"minimum={rule.minimum!r}")
    if rule.maximum is not None:
        parts.append(f"maximum={rule.maximum!r}")
    if rule.allowed:
        parts.append(f"allowed={_literal(tuple(rule.allowed))}")
    if rule.rubric:
        parts.append(f"rubric={_upper(node_id)}_{_upper(rule.rule_id)}_RUBRIC")
    if rule.tier != "small":
        parts.append(f"tier={rule.tier!r}")
    return f"VerifierRule({', '.join(parts)})"


def _branch_literal(branch: Branch) -> str:
    condition = branch.when
    condition_literal = (
        f"Condition(field={condition.field!r}, op={condition.op!r}, "
        f"value={_literal(condition.value)})"
    )
    return (
        f"Branch(branch_id={branch.branch_id!r}, when={condition_literal}, "
        f"terminal={branch.terminal!r})"
    )


def _node_kind(node: NodeBase) -> str:
    if isinstance(node, LLMNode):
        return "llm"
    if isinstance(node, ToolNode):
        return "tool"
    if isinstance(node, RouterNode):
        return "router"
    if isinstance(node, VerifierNode):
        return "verifier"
    if isinstance(node, FanOutNode):
        return "fanout"
    if isinstance(node, JoinNode):
        return "join"
    raise TypeError(f"unsupported node type {type(node).__name__}")


def _node_literal(node: NodeBase) -> str:
    parts = [
        f"id={node.id!r}",
        f"kind={_node_kind(node)!r}",
        f"inputs={_literal(tuple(node.inputs))}",
        f"timeout_ms={node.timeout_ms}",
    ]
    if node.label:
        parts.append(f"label={node.label!r}")
    if isinstance(node, LLMNode):
        parts.extend(
            [
                f"tier={node.tier!r}",
                f"system_prompt={_upper(node.id)}_PROMPT",
                f"temperature={node.temperature!r}",
                f"max_output_tokens={node.max_output_tokens}",
            ]
        )
        if node.model_override:
            parts.append(f"model_override={node.model_override!r}")
        if node.output_schema is not None:
            parts.append(f"output_schema=OUTPUT_SCHEMAS[{f'{node.id}.data'!r}]")
    elif isinstance(node, ToolNode):
        parts.extend(
            [
                f"tool_name={node.tool.name!r}",
                f"tool_kind={node.tool.kind!r}",
                "retry=RetryPolicy("
                f"max_attempts={node.retry.max_attempts}, "
                f"backoff_ms={node.retry.backoff_ms}, "
                f"jitter={node.retry.jitter})",
            ]
        )
    elif isinstance(node, RouterNode):
        branches = ", ".join(_branch_literal(branch) for branch in node.branches)
        parts.extend(
            [
                f"payload_type=OUTPUT_SCHEMAS[{f'{node.id}.payload'!r}]",
                f"branches=({branches})",
                f"default_branch={node.default_branch!r}",
                f"is_loop_head={node.is_loop_head!r}",
            ]
        )
    elif isinstance(node, VerifierNode):
        rules = ", ".join(_rule_literal(rule, node_id=node.id) for rule in node.rules)
        parts.extend(
            [
                f"target_type=OUTPUT_SCHEMAS[{f'{node.id}.target'!r}]",
                f"rules=({rules})",
                f"threshold={node.threshold!r}",
                f"on_fail={node.on_fail!r}",
            ]
        )
    elif isinstance(node, FanOutNode):
        parts.extend([f"branches_count={node.branches}", f"strategy={node.strategy!r}"])
        if node.variants:
            variants = ", ".join(
                "Variant("
                f"label={variant.label!r}, "
                f"temperature_delta={variant.temperature_delta!r}, "
                f"tier_override={variant.tier_override!r}, "
                f"prompt_suffix={variant.prompt_suffix!r})"
                for variant in node.variants
            )
            parts.append(f"variants=({variants})")
    elif isinstance(node, JoinNode):
        parts.extend([f"arity={node.arity}", f"mode={node.mode!r}", f"quorum={node.quorum!r}"])
    body = ",\n            ".join(parts)
    return f"NodeSpec(\n            {body},\n        )"


def _import_needs(graph: Graph) -> tuple[list[str], list[str]]:
    spec_names = ["EdgeSpec", "GraphSpec", "NodeSpec"]
    if any(isinstance(node, ToolNode) for node in graph.nodes.values()):
        spec_names.append("RetryPolicy")
    if any(isinstance(node, RouterNode) for node in graph.nodes.values()):
        spec_names.extend(["Branch", "Condition"])
    if any(isinstance(node, FanOutNode) and node.variants for node in graph.nodes.values()):
        spec_names.extend(["Variant"])
    if any(isinstance(node, VerifierNode) for node in graph.nodes.values()):
        spec_names.append("VerifierRule")
    return sorted(spec_names), [name for name, _ in _prompt_constants(graph)]


def _render_graph_module(genome: TopologyGenome) -> str:
    graph = genome.graph
    spec_names, prompt_names = _import_needs(graph)
    nodes = ",\n        ".join(_node_literal(node) for node in graph.nodes.values())
    edges = ",\n        ".join(
        "EdgeSpec(src=({!r}, {!r}), dst=({!r}, {!r}){}{})".format(
            edge.src.node,
            edge.src.port,
            edge.dst.node,
            edge.dst.port,
            f", when={edge.when!r}" if edge.when else "",
            ", loop_back=True" if edge.loop_back else "",
        )
        for edge in graph.edges
    )
    outputs = ", ".join(
        f"({name!r}, {ref.node!r}, {ref.port!r})" for name, ref in graph.outputs.items()
    )
    node_import = ""
    if prompt_names:
        node_import = f"from nodes import {', '.join(sorted(prompt_names))}\n"
    empty_edges = "" if graph.edges else "  # no edges: the entry node reads the request"
    return f'''"""Orchestration for genome {genome.genome_id or genome.content_hash()}.

Generated by TopoForge. The wiring is code: no JSON is loaded at run time, and no
framework sits between this file and the copied asyncio executor.
"""

from __future__ import annotations

{node_import}from runtime.spec import {", ".join(spec_names)}
from schemas import OUTPUT_SCHEMAS


def build_graph() -> GraphSpec:
    return GraphSpec(
        nodes=(
        {nodes},
        ),
        edges=({empty_edges}
        {edges},
        ),
        entry={graph.entry!r},
        outputs=({outputs},),
        max_loop_iterations={graph.max_loop_iterations},
    )
'''


def _render_schemas_module(graph: Graph) -> tuple[str, dict[str, str]]:
    plan, keys = _schema_plan(graph)
    source, names = render_schema_module(plan)
    schema_literals = ",\n    ".join(
        f"{key!r}: {pprint.pformat(plan[name].to_json_schema(), width=96, sort_dicts=False)}"
        for name, key in keys.items()
    )
    extra = (
        "\n\nOUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {\n    "
        f"{schema_literals},\n}}\n"
        "\n\nGRAPH_INPUT_SCHEMA: dict[str, Any] = OUTPUT_SCHEMAS['__input__']"
        "\nGRAPH_OUTPUT_SCHEMA: dict[str, Any] = OUTPUT_SCHEMAS['__output__']\n"
    )
    return source.rstrip() + extra, names


def _render_genome_module(genome: TopologyGenome) -> str:
    topology = genome.model_dump(mode="json")
    return f'''"""Genome snapshot carried by this service (audit trail and /v1/topology)."""

from __future__ import annotations

from typing import Any

GENOME_ID = {genome.genome_id or genome.content_hash()!r}
GENOME_HASH = {genome.content_hash()!r}
VERSION = "{__version__}"
DEADLINE_MS = {genome.budget.max_p95_latency_ms}
MAX_COST_USD_PER_RUN: float | None = {genome.budget.max_cost_usd_per_run!r}
MODEL_POLICY: dict[str, str] = {_literal(dict(genome.model_policy.tiers))}
TOPOLOGY: dict[str, Any] = {pprint.pformat(topology, width=96, sort_dicts=False)}
'''


def generate_tree(genome: TopologyGenome, *, track: str) -> GeneratedTree:
    """Generate every file of the service tree (unformatted)."""
    graph = genome.graph
    environment = Environment(
        loader=FileSystemLoader(str(_TEMPLATES)),
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
    )
    bundles = bundled_tools_for(genome)
    context: dict[str, Any] = {
        "genome_id": genome.genome_id or genome.content_hash(),
        "version": __version__,
        "track": track,
        "graph_output_model": _camel("GraphOutput"),
        "model_names": sorted(_schema_plan(graph)[1].values()),
        "deadline_ms": genome.budget.max_p95_latency_ms,
        "max_cost": genome.budget.max_cost_usd_per_run,
        "model_policy": dict(genome.model_policy.tiers),
        "node_names": sorted(graph.nodes),
        "uses_tools": any(isinstance(node, ToolNode) for node in graph.nodes.values()),
        "bundled_tools": [bundle.name for bundle in bundles],
    }
    files: dict[str, str] = {}
    schema_source, _names = _render_schemas_module(graph)
    files["service/schemas.py"] = schema_source
    files["service/nodes.py"] = _render_nodes_module(graph)
    files["service/graph.py"] = _render_graph_module(genome)
    files["service/genome.py"] = _render_genome_module(genome)
    for template_name, target in (
        ("main.py.j2", "service/main.py"),
        ("config.py.j2", "service/config.py"),
        ("pyproject.toml.j2", "service/pyproject.toml"),
        ("Dockerfile.j2", "service/Dockerfile"),
        ("dockerignore.j2", "service/.dockerignore"),
        ("docker-compose.yml.j2", "service/docker-compose.yml"),
        ("Makefile.j2", "service/Makefile"),
        ("env.example.j2", "service/.env.example"),
        ("tests/test_smoke.py.j2", "service/tests/test_smoke.py"),
        ("tests/test_schemas.py.j2", "service/tests/test_schemas.py"),
    ):
        template = environment.get_template(template_name)
        files[target] = template.render(**context)
    files["service/tests/__init__.py"] = ""
    files.update(render_tool_files(bundles))
    data: dict[str, bytes] = {
        path: blob for bundle in bundles for path, blob in bundle.data_files.items()
    }
    for module in _RUNTIME_MODULES:
        source_path = _RUNTIME_DIR / module
        if not source_path.is_file():
            raise FileNotFoundError(f"runtime module missing: {source_path}")
        files[f"service/runtime/{module}"] = source_path.read_text(encoding="utf-8")
    files["artifacts/genome.json"] = json.dumps(
        genome.model_dump(mode="json"), indent=2, ensure_ascii=False, sort_keys=True
    )
    return GeneratedTree(
        files=files,
        graph_input=entry_input_type(graph),
        graph_output=output_type(graph),
        data=data,
        bundles=bundles,
    )


def check_tool_support(genome: TopologyGenome) -> list[str]:
    """Tools an emitted service cannot supply are an emit-time error, not a runtime surprise."""
    return missing_tool_names(genome)


def preflight_diagnostics(genome: TopologyGenome) -> list[Diagnostic]:
    """W-02 (timeout sum vs P95 budget) plus emit-time readiness checks."""
    graph = genome.graph
    longest: dict[str, int] = {}
    for node_id in _topological_order(graph):
        best = 0
        for edge in graph.edges:
            if edge.dst.node == node_id and edge.src.node in longest:
                best = max(best, longest[edge.src.node])
        longest[node_id] = best + graph.nodes[node_id].timeout_ms
    total = max(longest.values()) if longest else 0
    diagnostics: list[Diagnostic] = []
    if total > genome.budget.max_p95_latency_ms:
        diagnostics.append(
            Diagnostic(
                code="W-02",
                severity="warning",
                message=(
                    f"worst-case node timeouts sum to {total} ms, above the P95 budget of "
                    f"{genome.budget.max_p95_latency_ms} ms; lower node timeouts or raise "
                    "the budget"
                ),
            )
        )
    for tool_name in check_tool_support(genome):
        diagnostics.append(
            Diagnostic(
                code="E-EMIT-01",
                severity="error",
                message=(
                    f"tool '{tool_name}' has no emitted implementation "
                    f"(built-ins: {sorted(BUILTIN_TOOL_NAMES)}, "
                    f"bundled: {sorted(BUNDLED_TOOL_SIGNATURES)})"
                ),
            )
        )
    return diagnostics


def _topological_order(graph: Graph) -> list[str]:
    remaining: dict[str, set[str]] = {node_id: set() for node_id in graph.nodes}
    for edge in graph.edges:
        if edge.dst.node in remaining:
            remaining[edge.dst.node].add(edge.src.node)
    order: list[str] = []
    ready = sorted(node_id for node_id, deps in remaining.items() if not deps)
    while ready:
        node_id = ready.pop(0)
        order.append(node_id)
        for candidate, deps in remaining.items():
            if node_id in deps:
                deps.discard(node_id)
                if not deps and candidate not in order and candidate not in ready:
                    ready.append(candidate)
        ready.sort()
    order.extend(sorted(set(graph.nodes) - set(order)))
    return order


def runtime_spec_files() -> Iterable[str]:
    return _RUNTIME_MODULES


def graph_spec(genome: TopologyGenome) -> spec.GraphSpec:
    return ir_bridge.genome_spec(genome)


__all__ = [
    "GeneratedTree",
    "check_tool_support",
    "entry_input_type",
    "generate_tree",
    "graph_spec",
    "output_type",
    "preflight_diagnostics",
    "runtime_spec_files",
]
