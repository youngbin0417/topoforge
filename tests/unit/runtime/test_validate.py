"""Runtime JSON Schema subset validation (what a verifier rule or the server uses)."""

from __future__ import annotations

from typing import Any

from topoforge.runtime.validate import validate_instance

OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "doc_type": {"enum": ["invoice", "contract"], "type": "string"},
        "total": {"type": "number"},
        "note": {"type": "string"},
    },
    "required": ["doc_type"],
    "additionalProperties": False,
}


def test_object_accepts_minimal_valid_value() -> None:
    outcome = validate_instance(OBJECT_SCHEMA, {"doc_type": "invoice", "total": 1})
    assert outcome.ok, outcome.errors


def test_object_rejects_missing_required_and_extra_fields() -> None:
    missing = validate_instance(OBJECT_SCHEMA, {"total": 1})
    assert not missing.ok
    assert any("doc_type" in error for error in missing.errors)

    extra = validate_instance(OBJECT_SCHEMA, {"doc_type": "invoice", "extra": 1})
    assert not extra.ok
    assert any("additional properties" in error for error in extra.errors)


def test_enum_and_type_mismatch_are_reported() -> None:
    bad_enum = validate_instance(OBJECT_SCHEMA, {"doc_type": "receipt"})
    assert not bad_enum.ok
    assert any("not one of" in error for error in bad_enum.errors)

    bad_type = validate_instance(OBJECT_SCHEMA, {"doc_type": "invoice", "total": "1"})
    assert not bad_type.ok
    assert any("expected number" in error for error in bad_type.errors)


def test_boolean_is_not_an_integer() -> None:
    schema = {"type": "integer"}
    assert validate_instance(schema, True).ok is False
    assert validate_instance(schema, 2).ok is True


def test_array_items_are_validated() -> None:
    schema = {"type": "array", "items": {"type": "string"}}
    outcome = validate_instance(schema, ["a", 2])
    assert not outcome.ok
    assert any("[1]" in error for error in outcome.errors)


def test_anyof_accepts_any_matching_branch() -> None:
    schema = {"anyOf": [{"type": "string"}, {"type": "integer"}]}
    assert validate_instance(schema, "x").ok
    assert validate_instance(schema, 3).ok
    assert not validate_instance(schema, [1]).ok


def test_map_schema_checks_every_value() -> None:
    schema = {"type": "object", "additionalProperties": {"type": "string"}}
    assert validate_instance(schema, {"a": "x"}).ok
    assert not validate_instance(schema, {"a": 1}).ok


def test_empty_schema_accepts_anything() -> None:
    assert validate_instance({}, {"anything": object}).ok
    assert validate_instance(None, 5).ok


def test_raise_for_errors_raises_schema_violation() -> None:
    import pytest

    from topoforge.runtime.deadline import SchemaViolationError

    with pytest.raises(SchemaViolationError):
        validate_instance(OBJECT_SCHEMA, {}).raise_for_errors()
