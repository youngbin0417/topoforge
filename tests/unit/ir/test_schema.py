"""JSON Schema emission from `TopoType` (SPEC §4.8, case 23)."""

from __future__ import annotations

from tests.unit.ir.helpers import LOAN_OBJECT
from topoforge.ir import ANY, NUMBER, STRING, TopoType


def test_schema_object_has_type_properties_required_and_additional() -> None:
    schema = LOAN_OBJECT.to_json_schema()
    assert schema["type"] == "object"
    assert schema["required"] == ["doc_type", "total"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["total"] == {"type": "number"}
    assert schema["properties"]["doc_type"] == {
        "type": "string",
        "enum": ["invoice", "contract"],
    }


def test_schema_open_object_allows_additional_properties() -> None:
    schema = TopoType(kind="object", fields={"a": STRING}, open=True).to_json_schema()
    assert schema["additionalProperties"] is True


def test_schema_array_nests_items() -> None:
    schema = TopoType(kind="array", items=NUMBER).to_json_schema()
    assert schema == {"type": "array", "items": {"type": "number"}}


def test_schema_map_becomes_additional_properties_object() -> None:
    schema = TopoType(kind="map", value_type=STRING).to_json_schema()
    assert schema == {"type": "object", "additionalProperties": {"type": "string"}}


def test_schema_union_becomes_any_of() -> None:
    schema = TopoType(kind="union", variants=(STRING, TopoType(kind="integer"))).to_json_schema()
    assert schema == {"anyOf": [{"type": "string"}, {"type": "integer"}]}


def test_schema_any_is_empty_schema() -> None:
    assert ANY.to_json_schema() == {}


def test_schema_enum_of_mixed_types_omits_type() -> None:
    mixed = TopoType(kind="enum", values=("a", 1))
    assert mixed.to_json_schema() == {"enum": ["a", 1]}


def test_schema_primitive_scalars() -> None:
    assert TopoType(kind="null").to_json_schema() == {"type": "null"}
    assert TopoType(kind="boolean").to_json_schema() == {"type": "boolean"}
    assert TopoType(kind="integer").to_json_schema() == {"type": "integer"}
