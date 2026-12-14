"""Node models: port contracts and field guards (SPEC §4.3, §4.4)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.unit.ir.helpers import LOAN_OBJECT
from topoforge.ir import (
    ANY,
    BOOLEAN,
    NUMBER,
    STRING,
    Branch,
    Condition,
    FanOutNode,
    JoinNode,
    LLMNode,
    PortRef,
    RetryPolicy,
    RouterNode,
    ToolNode,
    ToolRef,
    Variant,
    VerifierNode,
    VerifierRule,
)


def test_port_ref_renders_node_and_port() -> None:
    assert str(PortRef(node="extract", port="data")) == "extract.data"


def test_llm_outputs_text_and_data_ports() -> None:
    node = LLMNode(id="extract", system_prompt="p")
    assert node.outputs == {"text": STRING, "data": ANY}


def test_llm_data_port_carries_declared_schema() -> None:
    node = LLMNode(id="extract", system_prompt="p", output_schema=LOAN_OBJECT)
    assert node.outputs["data"] == LOAN_OBJECT


def test_llm_output_schema_must_be_object_or_array() -> None:
    with pytest.raises(ValidationError, match="output_schema must be an object or array"):
        LLMNode(id="extract", system_prompt="p", output_schema=STRING)


def test_llm_structured_output_requires_tier_small_or_higher() -> None:
    with pytest.raises(ValidationError, match="structured output requires tier >= small"):
        LLMNode(id="extract", system_prompt="p", tier="nano", output_schema=LOAN_OBJECT)


def test_node_id_must_be_snake_case() -> None:
    for bad in ("Extract", "9extract", "ex-tract", ""):
        with pytest.raises(ValidationError):
            LLMNode(id=bad, system_prompt="p")


def test_router_duplicate_branch_ids_rejected() -> None:
    branch = Branch(branch_id="ok", when=Condition(field="ok"))
    with pytest.raises(ValidationError, match="duplicate branch_id"):
        RouterNode(
            id="gate",
            branches=(branch, branch),
            default_branch="ok",
        )


def test_router_default_branch_must_exist() -> None:
    branch = Branch(branch_id="ok", when=Condition(field="ok"))
    with pytest.raises(ValidationError, match="default_branch must name one of branches"):
        RouterNode(
            id="gate",
            branches=(branch, Branch(branch_id="no", when=Condition(field="x"))),
            default_branch="missing",
        )


def test_router_outputs_value_and_route_enum() -> None:
    node = RouterNode(
        id="gate",
        payload_type=STRING,
        branches=(
            Branch(branch_id="cheap", when=Condition(field="len", op="lt", value=10)),
            Branch(branch_id="expensive", when=Condition(field="len", op="gte", value=10)),
        ),
        default_branch="expensive",
    )
    outputs = node.outputs
    assert outputs["value"] == STRING
    assert outputs["route"].kind == "enum"
    assert outputs["route"].values == ("cheap", "expensive")


def test_router_requires_at_least_two_branches() -> None:
    with pytest.raises(ValidationError):
        RouterNode(
            id="gate",
            branches=(Branch(branch_id="only", when=Condition()),),
            default_branch="only",
        )


def test_tool_node_outputs_result_and_ok() -> None:
    node = ToolNode(id="lookup", tool=ToolRef(name="runbook.search"))
    assert node.outputs == {"result": ANY, "ok": BOOLEAN}
    assert node.timeout_ms == 5_000


def test_tool_retry_policy_bounds() -> None:
    with pytest.raises(ValidationError):
        RetryPolicy(max_attempts=9)


def test_verifier_outputs_value_ok_score_issues() -> None:
    node = VerifierNode(
        id="check",
        target_type=LOAN_OBJECT,
        rules=(VerifierRule(rule_id="schema", kind="json_schema", json_schema=LOAN_OBJECT),),
    )
    assert node.outputs["value"] == LOAN_OBJECT
    assert node.outputs["ok"] == BOOLEAN
    assert node.outputs["score"] == NUMBER
    assert node.outputs["issues"].kind == "array"


def test_verifier_requires_at_least_one_rule() -> None:
    with pytest.raises(ValidationError):
        VerifierNode(id="check", target_type=STRING, rules=())


def test_fanout_outputs_one_port_per_branch_inheriting_input_type() -> None:
    node = FanOutNode(id="fan", inputs={"in": STRING}, branches=3)
    assert set(node.outputs) == {"out_0", "out_1", "out_2"}
    assert all(t == STRING for t in node.outputs.values())


def test_fanout_variants_length_must_match_branches() -> None:
    with pytest.raises(ValidationError, match="variants length must equal branches"):
        FanOutNode(
            id="fan",
            branches=3,
            variants=(Variant(label="cool"), Variant(label="hot")),
        )


def test_fanout_variants_accepted_when_len_matches() -> None:
    node = FanOutNode(
        id="fan",
        branches=2,
        variants=(Variant(label="cool", temperature_delta=-0.2), Variant(label="hot")),
    )
    assert len(node.variants) == node.branches


def test_join_quorum_mode_needs_quorum_in_range() -> None:
    with pytest.raises(ValidationError, match="quorum mode needs 2 <= quorum <= arity"):
        JoinNode(id="join", arity=3, mode="quorum", quorum=4)


def test_join_quorum_mode_accepts_valid_quorum() -> None:
    node = JoinNode(id="join", arity=3, mode="quorum", quorum=2)
    assert node.quorum == 2


def test_join_output_agreement_is_number() -> None:
    node = JoinNode(id="join", inputs={"in_0": STRING, "in_1": STRING}, arity=2)
    assert node.outputs["out"] == STRING
    assert node.outputs["agreement"] == NUMBER


def test_nodes_are_frozen_and_forbid_extra_fields() -> None:
    node = LLMNode(id="extract", system_prompt="p")
    with pytest.raises(ValidationError):
        node.temperature = 1.0
    with pytest.raises(ValidationError):
        LLMNode(id="extract", system_prompt="p", unknown_field=1)


def test_system_prompt_cannot_be_empty() -> None:
    with pytest.raises(ValidationError):
        LLMNode(id="extract", system_prompt="")
