"""Static validation rules V-01..V-14 and W-01/W-03 (SPEC §4.6, §4.9 cases 11, 13-21)."""

from __future__ import annotations

from tests.unit.ir.helpers import (
    LOAN_OBJECT,
    build_graph,
    codes,
    edge,
    errors,
    fanout_join_graph,
    llm,
    loop_graph,
    ref,
    two_llm_graph,
    verified_graph,
)
from topoforge.ir import (
    ANY,
    STRING,
    ToolNode,
    ToolRef,
    TopoType,
    VerifierNode,
    VerifierRule,
    validate_graph,
)


def test_validate_two_llm_graph_has_no_diagnostics() -> None:
    assert validate_graph(two_llm_graph()) == []


def test_validate_verified_seed_graph_has_no_diagnostics() -> None:
    assert validate_graph(verified_graph()) == []


def test_validate_missing_entry_reports_v01() -> None:
    graph = two_llm_graph().model_copy(update={"entry": "plan"})
    diagnostics = validate_graph(graph)
    assert "V-01" in codes(diagnostics)
    message = next(d.message for d in diagnostics if d.code == "V-01")
    assert "plan" in message


def test_validate_unknown_input_port_reports_v02() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"in": STRING})],
        [edge("a.text", "b.input")],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-02" in codes(diagnostics)
    message = next(d.message for d in diagnostics if d.code == "V-02")
    assert "'b.input'" in message
    assert "in" in message  # actual port list is offered


def test_validate_unknown_output_port_reports_v02() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"in": STRING})],
        [edge("a.result", "b.in")],
        entry="a",
        outputs={"final": "b.text"},
    )
    assert "V-02" in codes(validate_graph(graph))


def test_validate_unknown_edge_node_reports_v02() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"in": STRING})],
        [edge("ghost.text", "b.in")],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-02" in codes(diagnostics)
    assert any("ghost" in d.message for d in diagnostics if d.code == "V-02")


def test_validate_unconnected_input_reports_v03() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"in": STRING})],
        [],
        entry="a",
        outputs={"final": "a.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-03" in codes(diagnostics)
    assert any("b.in" in d.message for d in diagnostics if d.code == "V-03")


def test_validate_text_into_object_port_reports_v04() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"in": LOAN_OBJECT})],
        [edge("a.text", "b.in")],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-04" in codes(diagnostics)
    assert any("type mismatch" in d.message for d in diagnostics if d.code == "V-04")


def test_validate_any_into_string_port_reports_v04_with_v05_tag() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"context": STRING})],
        [edge("a.data", "b.context")],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    v04 = [d for d in diagnostics if d.code == "V-04"]
    assert len(v04) == 1
    assert "V-05" in v04[0].message
    assert "output_schema" in v04[0].message  # resolution hint required by SPEC §4.6


def test_validate_closed_object_extra_field_reports_v04_with_v05_tag() -> None:
    wide = TopoType(
        kind="object",
        fields={**LOAN_OBJECT.fields, "extra": STRING},
        required=LOAN_OBJECT.required,
    )
    graph = build_graph(
        [llm("a", output_schema=wide), llm("b", inputs={"in": LOAN_OBJECT})],
        [edge("a.data", "b.in")],
        entry="a",
        outputs={"final": "b.text"},
    )
    v04 = [d for d in validate_graph(graph) if d.code == "V-04"]
    assert v04, "structured object with an extra field must not reach a closed port"
    assert "V-05" in v04[0].message
    assert "extra" in v04[0].message
    assert "open=true" in v04[0].message
    v04 = [d for d in validate_graph(graph) if d.code == "V-04"]
    assert v04, "structured object with an extra field must not reach a closed port"
    assert "V-05" in v04[0].message


def test_validate_unguarded_cycle_reports_v06() -> None:
    graph = build_graph(
        [llm("a", inputs={"context": STRING}), llm("b", inputs={"in": STRING})],
        [edge("a.text", "b.in"), edge("b.text", "a.context", loop_back=True)],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-06" in codes(diagnostics)
    assert any("unguarded cycle" in d.message for d in diagnostics if d.code == "V-06")


def test_validate_self_loop_reports_v06() -> None:
    graph = build_graph(
        [llm("a", inputs={"context": STRING})],
        [edge("a.text", "a.context", loop_back=True)],
        entry="a",
        outputs={"final": "a.text"},
    )
    assert "V-06" in codes(validate_graph(graph))


def test_validate_loop_head_cycle_with_iterations_passes() -> None:
    assert validate_graph(loop_graph(max_loop_iterations=1)) == []


def test_validate_loop_without_iterations_reports_v06() -> None:
    diagnostics = validate_graph(loop_graph(max_loop_iterations=0))
    assert "V-06" in codes(diagnostics)
    assert any("max_loop_iterations" in d.message for d in diagnostics if d.code == "V-06")


def test_validate_gate_on_non_router_reports_v07() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"context": STRING})],
        [edge("a.text", "b.context", when="ok")],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-07" in codes(diagnostics)
    assert any("not sourced from a router" in d.message for d in diagnostics if d.code == "V-07")


def test_validate_unknown_branch_reports_v07() -> None:
    graph = loop_graph().model_copy(
        update={
            "edges": (
                edge("draft.text", "gate.in"),
                edge("gate.value", "check.in", when="maybe"),
                edge("check.value", "draft.context", loop_back=True),
            )
        }
    )
    diagnostics = validate_graph(graph)
    assert "V-07" in codes(diagnostics)
    assert any("'maybe'" in d.message for d in diagnostics if d.code == "V-07")


def test_validate_fanout_join_arity_mismatch_reports_v08() -> None:
    graph = fanout_join_graph(join_arity=3, wired=2)
    diagnostics = validate_graph(graph)
    assert "V-08" in codes(diagnostics)
    message = next(d.message for d in diagnostics if d.code == "V-08")
    assert "arity 3" in message
    assert "2 inputs bound" in message


def test_validate_fanout_join_fully_wired_passes() -> None:
    assert validate_graph(fanout_join_graph(join_arity=3, wired=3)) == []


def test_validate_unregistered_tool_reports_v09() -> None:
    lookup = ToolNode(id="lookup", tool=ToolRef(name="runbook_search"), inputs={"args": ANY})
    graph = build_graph(
        [llm("a"), lookup],
        [edge("a.text", "lookup.args")],
        entry="a",
        outputs={"final": "lookup.result"},
    )
    diagnostics = validate_graph(graph)
    assert "V-09" in codes(diagnostics)
    assert any("runbook_search" in d.message for d in diagnostics if d.code == "V-09")


def test_validate_registered_tool_clears_v09() -> None:
    lookup = ToolNode(id="lookup", tool=ToolRef(name="runbook_search"), inputs={"args": ANY})
    graph = build_graph(
        [llm("a"), lookup],
        [edge("a.text", "lookup.args")],
        entry="a",
        outputs={"final": "lookup.result"},
    )
    diagnostics = validate_graph(graph, tools={"runbook_search": (ANY, ANY)})
    assert "V-09" not in codes(diagnostics)
    assert errors(diagnostics) == []


def test_validate_orphan_node_reports_v10() -> None:
    graph = build_graph(
        [
            llm("first", inputs={"context": STRING}),
            llm("second", inputs={"context": STRING}),
            llm("orphan"),
        ],
        [edge("first.text", "second.context")],
        entry="first",
        outputs={"final": "second.text"},
    )
    diagnostics = validate_graph(graph)
    assert codes(diagnostics) == ["V-10"]
    assert any("orphan" in d.message for d in diagnostics if d.code == "V-10")


def test_validate_output_pointing_at_missing_port_reports_v11() -> None:
    graph = two_llm_graph().model_copy(update={"outputs": {"final": ref("second.nope")}})
    assert "V-11" in codes(validate_graph(graph))


def test_validate_empty_outputs_reports_v12() -> None:
    graph = two_llm_graph().model_copy(update={"outputs": {}})
    assert "V-12" in codes(validate_graph(graph))


def test_validate_two_writers_on_one_port_reports_v13() -> None:
    graph = build_graph(
        [llm("a"), llm("b", inputs={"in": STRING}), llm("c", inputs={"in": STRING})],
        [edge("a.text", "b.in"), edge("a.text", "c.in"), edge("b.text", "c.in")],
        entry="a",
        outputs={"final": "c.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-13" in codes(diagnostics)
    assert any("2 non-loop writers" in d.message for d in diagnostics if d.code == "V-13")


def test_validate_entry_input_written_by_non_loop_edge_reports_v13() -> None:
    graph = build_graph(
        [llm("a", inputs={"context": STRING}), llm("b", inputs={"in": STRING})],
        [edge("a.text", "b.in"), edge("b.text", "a.context")],
        entry="a",
        outputs={"final": "b.text"},
    )
    diagnostics = validate_graph(graph)
    assert "V-13" in codes(diagnostics)
    assert any("non-loop edge" in d.message for d in diagnostics if d.code == "V-13")


def test_validate_json_schema_rule_without_schema_reports_v14() -> None:
    check = VerifierNode(
        id="check",
        target_type=STRING,
        inputs={"in": ANY},
        rules=(VerifierRule(rule_id="schema", kind="json_schema"),),
    )
    graph = build_graph(
        [llm("a"), check],
        [edge("a.text", "check.in")],
        entry="a",
        outputs={"final": "check.value"},
    )
    diagnostics = validate_graph(graph)
    assert "V-14" in codes(diagnostics)
    assert any("schema" in d.message for d in diagnostics if d.code == "V-14")


def test_validate_structured_output_leaving_as_graph_output_warns_w01() -> None:
    graph = build_graph(
        [llm("extract", output_schema=LOAN_OBJECT)],
        [],
        entry="extract",
        outputs={"final": "extract.data"},
    )
    diagnostics = validate_graph(graph)
    assert codes(diagnostics) == ["W-01"]
    assert diagnostics[0].severity == "warning"


def test_validate_structured_output_to_non_verifier_warns_w01() -> None:
    graph = build_graph(
        [
            llm("extract", output_schema=LOAN_OBJECT),
            ToolNode(id="lookup", tool=ToolRef(name="runbook_search"), inputs={"args": ANY}),
        ],
        [edge("extract.data", "lookup.args")],
        entry="extract",
        outputs={"final": "lookup.result"},
    )
    diagnostics = validate_graph(graph, tools={"runbook_search": (ANY, ANY)})
    assert codes(diagnostics) == ["W-01"]
    assert "lookup" in diagnostics[0].message


def test_validate_unconnected_fanout_branch_warns_w03() -> None:
    graph = fanout_join_graph(join_arity=2, wired=2)
    diagnostics = validate_graph(graph)
    assert "W-03" in codes(diagnostics)
    assert errors(diagnostics) == []
    assert any("out_2" in d.message for d in diagnostics if d.code == "W-03")


def test_validate_is_side_effect_free_and_repeatable() -> None:
    graph = two_llm_graph()
    before = graph.model_dump()
    first = [d.model_dump() for d in validate_graph(graph)]
    second = [d.model_dump() for d in validate_graph(graph)]
    assert first == second
    assert graph.model_dump() == before
