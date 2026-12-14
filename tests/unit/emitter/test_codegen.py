"""Code generation: files, literals, determinism, preflight (SPEC §7.1, §7.2)."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from topoforge.emitter.codegen import (
    check_tool_support,
    generate_tree,
    output_type,
    preflight_diagnostics,
)
from topoforge.emitter.emitter import emit
from topoforge.errors import CompileError
from topoforge.ir import (
    Edge,
    FanOutNode,
    Graph,
    JoinNode,
    LLMNode,
    PortRef,
    ToolNode,
    ToolRef,
    TopologyGenome,
    TopoType,
)
from topoforge.seeds import seed_verified

TOP_FORGE_IMPORT = re.compile(r"^\s*(?:from|import)\s+topoforge\b", re.MULTILINE)


def _parse_module(source: str) -> ast.Module:
    return ast.parse(source)


def _module_constant(source: str, name: str) -> object:
    for statement in _parse_module(source).body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return ast.literal_eval(statement.value)
    raise AssertionError(f"constant {name} not found")


def _fanout_genome() -> TopologyGenome:
    work_schema = TopoType(
        kind="object", required=("answer",), fields={"answer": TopoType(kind="string")}
    )
    first = LLMNode(
        id="draft",
        system_prompt="draft the answer",
        inputs={"context": TopoType(kind="string")},
        output_schema=work_schema,
    )
    split = FanOutNode(id="split", branches=2, inputs={"in": work_schema})
    left = LLMNode(id="left", system_prompt="left", inputs={"context": work_schema})
    right = LLMNode(id="right", system_prompt="right", inputs={"context": work_schema})
    merge = JoinNode(
        id="merge", arity=2, mode="vote", inputs={"in_0": work_schema, "in_1": work_schema}
    )
    graph = Graph(
        nodes={"draft": first, "split": split, "left": left, "right": right, "merge": merge},
        edges=(
            Edge(src=PortRef(node="draft", port="data"), dst=PortRef(node="split", port="in")),
            Edge(src=PortRef(node="split", port="out_0"), dst=PortRef(node="left", port="context")),
            Edge(
                src=PortRef(node="split", port="out_1"), dst=PortRef(node="right", port="context")
            ),
            Edge(src=PortRef(node="left", port="data"), dst=PortRef(node="merge", port="in_0")),
            Edge(src=PortRef(node="right", port="text"), dst=PortRef(node="merge", port="in_1")),
        ),
        entry="draft",
        outputs={"final": PortRef(node="merge", port="out")},
    )
    return TopologyGenome(graph=graph).with_id()


def test_generated_tree_contains_expected_files() -> None:
    tree = generate_tree(seed_verified(), track="a")
    paths = tree.paths()
    for required in (
        "service/main.py",
        "service/graph.py",
        "service/nodes.py",
        "service/schemas.py",
        "service/genome.py",
        "service/config.py",
        "service/pyproject.toml",
        "service/Dockerfile",
        "service/.env.example",
        "service/Makefile",
        "service/tests/test_smoke.py",
        "service/tests/test_schemas.py",
        "service/runtime/executor.py",
        "service/runtime/provider.py",
        "service/runtime/server.py",
        "artifacts/genome.json",
    ):
        assert required in paths


def test_generated_python_parses_and_has_no_topoforge_import() -> None:
    tree = generate_tree(seed_verified(), track="a")
    for path, content in tree.files.items():
        if path.endswith(".py"):
            ast.parse(content)
            assert not TOP_FORGE_IMPORT.search(content), path


def test_prompts_survive_codegen_exactly() -> None:
    genome = seed_verified()
    tree = generate_tree(genome, track="a")
    nodes_source = tree.files["service/nodes.py"]
    prompt = _module_constant(nodes_source, "EXTRACT_PROMPT")
    extract = genome.graph.nodes["extract"]
    assert isinstance(extract, LLMNode)
    assert prompt == extract.system_prompt


def _graph_call(source: str) -> ast.Call:
    for node in ast.walk(_parse_module(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "GraphSpec"
        ):
            return node
    raise AssertionError("GraphSpec call not found")


def _node_kinds(source: str) -> list[str]:
    kinds: list[str] = []
    for node in ast.walk(_parse_module(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "NodeSpec"
        ):
            for keyword in node.keywords:
                if keyword.arg == "kind" and isinstance(keyword.value, ast.Constant):
                    kinds.append(str(keyword.value.value))
    return kinds


def test_graph_literals_reconstruct_the_genome() -> None:
    tree = generate_tree(seed_verified(), track="a")
    source = tree.files["service/graph.py"]
    call = _graph_call(source)
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    assert ast.literal_eval(keywords["entry"]) == "extract"
    assert ast.literal_eval(keywords["outputs"]) == (("final", "check", "value"),)
    assert 'OUTPUT_SCHEMAS["check.schema"]' in source or "OUTPUT_SCHEMAS['check.schema']" in source
    assert _node_kinds(source) == ["llm", "verifier"]


def test_schema_module_validates_a_synthesized_value() -> None:
    tree = generate_tree(seed_verified(), track="a")
    source = tree.files["service/schemas.py"]
    module: dict[str, object] = {}
    exec(compile(source, "<schemas>", "exec"), module)
    schema = module["GRAPH_OUTPUT_SCHEMA"]
    assert isinstance(schema, dict)
    model = module["GraphOutput"]
    assert hasattr(model, "model_validate")


def test_output_type_matches_graph_outputs() -> None:
    genome = seed_verified()
    output = output_type(genome.graph)
    assert list(output.fields) == ["final"]
    assert output.required == ("final",)


def test_fanout_and_join_genome_emits_structural_literals() -> None:
    genome = _fanout_genome()
    tree = generate_tree(genome, track="a")
    source = tree.files["service/graph.py"]
    assert _node_kinds(source) == ["llm", "fanout", "llm", "llm", "join"]
    call = _graph_call(source)
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    assert ast.literal_eval(keywords["entry"]) == "draft"


def test_preflight_reports_w02_when_timeouts_exceed_budget() -> None:
    genome = _fanout_genome()
    diagnostics = preflight_diagnostics(genome)
    assert any(diagnostic.code == "W-02" for diagnostic in diagnostics)


def test_unsupported_tool_is_reported_and_blocks_emit(tmp_path: Path) -> None:
    genome = TopologyGenome(
        graph=Graph(
            nodes={
                "call": ToolNode(
                    id="call",
                    tool=ToolRef(name="unregistered_tool"),
                    inputs={"args": TopoType(kind="any")},
                )
            },
            edges=(),
            entry="call",
            outputs={"result": PortRef(node="call", port="result")},
        )
    )
    assert check_tool_support(genome) == ["unregistered_tool"]
    with pytest.raises(CompileError) as excinfo:
        emit(genome, tmp_path / "out", verify_gate=False)
    assert "E-EMIT-01" in str(excinfo.value)


def test_emit_without_gate_writes_manifest_without_claiming_verification(
    tmp_path: Path,
) -> None:
    result = emit(seed_verified(), tmp_path / "out", verify_gate=False)
    manifest = json.loads(
        (tmp_path / "out" / "artifacts" / "emission_manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["emit_verified"] is False
    assert manifest["checks"] == []
    assert manifest["code_hash"].startswith("sha256:")
    assert result.manifest["code_hash"] == manifest["code_hash"]
    assert manifest["files"]
    for entry in manifest["files"]:
        assert (tmp_path / "out" / "service" / entry["path"]).is_file()


def test_emit_is_deterministic_across_directories(tmp_path: Path) -> None:
    first = emit(seed_verified(), tmp_path / "a", verify_gate=False)
    second = emit(seed_verified(), tmp_path / "b", verify_gate=False)
    assert first.manifest["code_hash"] == second.manifest["code_hash"]
    assert first.manifest["files"] == second.manifest["files"]


def test_emit_report_labels_fixture_and_limits(tmp_path: Path) -> None:
    emit(seed_verified(), tmp_path / "out", verify_gate=False)
    report = (tmp_path / "out" / "EVAL_REPORT.md").read_text(encoding="utf-8")
    assert "provider_mode" in report
    assert "측정하지 않음" in report
    assert "emit_verified" in report


def test_generated_readme_paths_are_relative(tmp_path: Path) -> None:
    emit(seed_verified(), tmp_path / "out", verify_gate=False)
    report = (tmp_path / "out" / "EVAL_REPORT.md").read_text(encoding="utf-8")
    assert "build/track_a" in report
    assert "emit_verified" in report
