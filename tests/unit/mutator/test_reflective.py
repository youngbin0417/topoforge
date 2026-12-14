"""Reflective mutation: evidence in, targeted repair out (SPEC §5.4)."""

from __future__ import annotations

import random

from topoforge.ir import LLMNode, VerifierNode, validate_graph
from topoforge.mutator import (
    REFLECTIVE_MUTATIONS,
    ContextAugment,
    FailureTrace,
    MutationContext,
    PromptPatch,
    ReflectionEvidence,
    SchemaRepair,
    StructureRepair,
    scored_llm,
)
from topoforge.seeds import seed_naive, seed_parallel, seed_verified

TOOLS = {"runbook_search": (None, None)}


def evidence(failure_class: str, count: int = 4) -> ReflectionEvidence:
    return ReflectionEvidence.from_traces(
        FailureTrace(item_id=f"item_{index}", failure_class=failure_class) for index in range(count)
    )


def ctx(failure_class: str, count: int = 4, **kwargs: object) -> MutationContext:
    return MutationContext(evidence=evidence(failure_class, count), **kwargs)  # type: ignore[arg-type]


def errors(genome: object) -> list[str]:
    return [d.code for d in validate_graph(genome.graph, tools=TOOLS) if d.severity == "error"]  # type: ignore[attr-defined]


# --- the property that separates R from S ------------------------------------------------------


def test_every_reflective_operator_returns_none_without_evidence() -> None:
    genome = seed_verified()
    for operator in REFLECTIVE_MUTATIONS:
        assert operator(genome, random.Random(0), MutationContext()) is None
        assert (
            operator(genome, random.Random(0), MutationContext(evidence=ReflectionEvidence()))
            is None
        )


def test_evidence_groups_items_by_class_and_counts_them() -> None:
    traces = [
        FailureTrace(item_id="a", failure_class="unit_scale"),
        FailureTrace(item_id="b", failure_class="unit_scale"),
        FailureTrace(item_id="c", failure_class="schema_invalid"),
        FailureTrace(item_id="d", failure_class="harness_error"),
    ]
    digest = ReflectionEvidence.from_traces(traces)
    assert digest.count("unit_scale") == 2
    assert digest.items("unit_scale") == ("a", "b")
    assert "harness_error" not in digest.actionable()
    assert digest.count("reasoning_depth") == 0


def test_scored_llm_walks_back_from_the_output_through_the_verifier() -> None:
    node = scored_llm(seed_verified().graph)
    assert isinstance(node, LLMNode)
    assert node.id == "extract"


# --- R-1 ----------------------------------------------------------------------------------------


def test_prompt_patch_appends_one_correction_and_records_the_evidence() -> None:
    genome = seed_verified()
    patched = PromptPatch()(genome, random.Random(0), ctx("unit_scale", 7))
    assert patched is not None
    node = patched.graph.nodes["extract"]
    assert isinstance(node, LLMNode)
    assert PromptPatch.CORRECTIONS["unit_scale"] in node.system_prompt
    assert patched.lineage.operators[-1] == "R-1.prompt_patch:extract:unit_scale(7 items)"
    assert errors(patched) == []


def test_prompt_patch_stops_after_three_patches_even_with_room_to_grow() -> None:
    genome = seed_verified()
    node = genome.graph.nodes["extract"]
    assert isinstance(node, LLMNode)
    long_prompt = (node.system_prompt + " ") * 12  # ~2.4k chars, so growth never binds
    widened = node.model_copy(update={"system_prompt": long_prompt})
    genome = genome.model_copy(
        update={
            "graph": genome.graph.model_copy(
                update={"nodes": {"extract": widened, "check": genome.graph.nodes["check"]}}
            )
        }
    )
    for failure_class in ("missing_field", "unit_scale", "wrong_enum"):
        patched = PromptPatch()(genome, random.Random(0), ctx(failure_class))
        assert patched is not None, failure_class
        genome = patched
    # A fourth patch is refused by the count, not by the growth budget or by the sentence check.
    assert PromptPatch()(genome, random.Random(0), ctx("missing_field")) is None
    assert (
        sum(1 for op in genome.lineage.operators if op.startswith("R-1.prompt_patch:extract:")) == 3
    )


def test_prompt_patch_refuses_a_growth_beyond_the_budget() -> None:
    genome = seed_verified()
    tight = MutationContext(evidence=evidence("unit_scale"), max_prompt_growth=0.0)
    huge = "x" * 400
    hinted = MutationContext(evidence=evidence("unit_scale"), reflection_hints={"unit_scale": huge})
    assert PromptPatch()(genome, random.Random(0), hinted) is None
    # The floor allows exactly one sentence, never an unbounded one.
    assert PromptPatch()(genome, random.Random(0), tight) is not None


def test_prompt_patch_prefers_the_real_mode_hint_over_the_fixed_sentence() -> None:
    hint = "State every amount in the currency the page prints, with no conversion."
    patched = PromptPatch()(
        seed_verified(),
        random.Random(0),
        MutationContext(evidence=evidence("unit_scale"), reflection_hints={"unit_scale": hint}),
    )
    assert patched is not None
    node = patched.graph.nodes["extract"]
    assert isinstance(node, LLMNode)
    assert hint in node.system_prompt


# --- R-2 ----------------------------------------------------------------------------------------


def test_schema_repair_describes_the_first_undescribed_field_once() -> None:
    genome = seed_verified()
    repaired = SchemaRepair()(genome, random.Random(0), ctx("schema_invalid"))
    assert repaired is not None
    node = repaired.graph.nodes["extract"]
    assert isinstance(node, LLMNode) and node.output_schema is not None
    assert repaired.lineage.operators[-1] == "R-2.schema_repair:extract:amounts:description"
    assert node.output_schema.fields["amounts"].description
    second = SchemaRepair()(repaired, random.Random(0), ctx("schema_invalid"))
    assert second is not None
    assert second.lineage.operators[-1] != repaired.lineage.operators[-1]


def test_schema_repair_relaxes_required_only_after_every_field_is_described() -> None:
    genome = seed_verified()
    current = genome
    for _ in range(6):  # five top-level fields, then the required list
        repaired = SchemaRepair()(current, random.Random(0), ctx("missing_field"))
        assert repaired is not None
        current = repaired
    assert any(op.endswith(":not_required") for op in current.lineage.operators)


def test_schema_repair_needs_an_object_schema() -> None:
    genome = seed_naive()
    node = genome.graph.nodes["extract"]
    assert isinstance(node, LLMNode)
    bare = node.model_copy(update={"output_schema": None})
    graph = genome.graph.model_copy(update={"nodes": {"extract": bare}})
    stripped = genome.model_copy(update={"graph": graph})
    assert SchemaRepair()(stripped, random.Random(0), ctx("schema_invalid")) is None


# --- R-3 ----------------------------------------------------------------------------------------


def test_structure_repair_turns_an_existing_verifier_into_a_repair_verifier() -> None:
    repaired = StructureRepair()(seed_verified(), random.Random(0), ctx("schema_invalid", 3))
    assert repaired is not None
    check = repaired.graph.nodes["check"]
    assert isinstance(check, VerifierNode)
    assert check.on_fail == "repair"
    assert repaired.lineage.operators[-1] == "R-3.structure_repair:extract:repair:check(3 items)"


def test_structure_repair_needs_three_failures() -> None:
    assert StructureRepair()(seed_verified(), random.Random(0), ctx("schema_invalid", 2)) is None


def test_structure_repair_inserts_a_verifier_when_none_exists() -> None:
    """A schema-checked LLM feeding a merge join (no verifier) gets the verifier it lacks."""
    genome = seed_parallel()
    repaired = StructureRepair()(genome, random.Random(0), ctx("schema_invalid", 4))
    assert repaired is not None
    assert repaired.lineage.operators[-1].startswith("R-3.structure_repair:extract_")
    assert errors(repaired) == []


# --- R-4 ----------------------------------------------------------------------------------------


def test_context_augment_adds_the_retrieval_tool_and_a_retrieved_port() -> None:
    genome = seed_naive()
    augmented = ContextAugment()(
        genome, random.Random(0), ctx("context_insufficient", 9, tools=TOOLS)
    )
    assert augmented is not None
    assert augmented.lineage.operators[-1] == "R-4.context_augment:extract:runbook_search(9 items)"
    node = augmented.graph.nodes["extract"]
    assert isinstance(node, LLMNode) and "retrieved" in node.inputs
    tool_node = next(n for n in augmented.graph.nodes.values() if n.kind == "tool")
    assert tool_node.tool.name == "runbook_search"
    assert errors(augmented) == []


def test_context_augment_needs_a_retrieval_tool_in_the_registry() -> None:
    assert ContextAugment()(seed_naive(), random.Random(0), ctx("context_insufficient")) is None


def test_context_augment_happens_once_per_node() -> None:
    first = ContextAugment()(
        seed_naive(), random.Random(0), ctx("context_insufficient", tools=TOOLS)
    )
    assert first is not None
    assert (
        ContextAugment()(first, random.Random(0), ctx("context_insufficient", tools=TOOLS)) is None
    )


# --- determinism --------------------------------------------------------------------------------


def test_reflective_mutation_is_deterministic_for_the_same_evidence() -> None:
    genome = seed_verified()
    left = PromptPatch()(genome, random.Random(0), ctx("unit_scale"))
    right = PromptPatch()(genome, random.Random(0), ctx("unit_scale"))
    assert left is not None and right is not None
    assert left.genome_id == right.genome_id
    assert left.content_hash() == right.content_hash()
