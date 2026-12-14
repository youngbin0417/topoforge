"""Static subtyping of the `TopoType` lattice (SPEC §4.2, cases 1-10)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from topoforge.ir import ANY, NUMBER, STRING, TopoType


def enum(*values: str) -> TopoType:
    return TopoType(kind="enum", values=values)


def obj(*names: str, open_: bool = False) -> TopoType:
    return TopoType(kind="object", fields={n: STRING for n in names}, open=open_)


# --- cases 1-10 ----------------------------------------------------------------


def test_types_integer_assignable_to_number() -> None:
    ok, why = TopoType(kind="integer").is_assignable_to(NUMBER)
    assert ok, why


def test_types_number_not_assignable_to_integer() -> None:
    ok, why = NUMBER.is_assignable_to(TopoType(kind="integer"))
    assert not ok
    assert "V-05" in why


def test_types_narrow_enum_assignable_to_wider_enum() -> None:
    ok, why = enum("a", "b").is_assignable_to(enum("a", "b", "c"))
    assert ok, why


def test_types_enum_with_extra_value_rejected_with_v05_reason() -> None:
    ok, why = enum("a", "c").is_assignable_to(enum("a", "b"))
    assert not ok
    assert "V-05" in why
    assert "'c'" in why
    assert "widen" in why  # SPEC §4.6: the message must carry a way out


def test_types_enum_assignable_to_string() -> None:
    ok, why = enum("a", "b").is_assignable_to(STRING)
    assert ok, why


def test_types_object_with_extra_field_rejected_by_closed_target() -> None:
    ok, why = obj("a", "b").is_assignable_to(obj("a"))
    assert not ok
    assert "V-05" in why
    assert "open=true" in why


def test_types_object_with_extra_field_allowed_by_open_target() -> None:
    ok, why = obj("a", "b").is_assignable_to(obj("a", open_=True))
    assert ok, why


def test_types_any_not_assignable_to_string() -> None:
    ok, why = ANY.is_assignable_to(STRING)
    assert not ok
    assert "V-05" in why
    assert "output_schema" in why


@pytest.mark.parametrize("src", [STRING, NUMBER, enum("a", "b"), obj("a"), TopoType(kind="null")])
def test_types_any_target_accepts_every_type(src: TopoType) -> None:
    ok, why = src.is_assignable_to(ANY)
    assert ok, why


def test_types_array_is_covariant() -> None:
    ints = TopoType(kind="array", items=TopoType(kind="integer"))
    nums = TopoType(kind="array", items=NUMBER)
    ok, why = ints.is_assignable_to(nums)
    assert ok, why


# --- unions, objects, maps ----------------------------------------------------


def test_types_union_source_requires_every_variant_assignable() -> None:
    src = TopoType(kind="union", variants=(STRING, TopoType(kind="integer")))
    ok, why = src.is_assignable_to(NUMBER)
    assert not ok
    assert "union variant" in why


def test_types_union_source_assignable_when_all_variants_fit() -> None:
    src = TopoType(kind="union", variants=(STRING, enum("a", "b")))
    ok, why = src.is_assignable_to(STRING)
    assert ok, why


def test_types_union_target_accepts_one_matching_variant() -> None:
    target = TopoType(kind="union", variants=(TopoType(kind="integer"), STRING))
    ok, why = STRING.is_assignable_to(target)
    assert ok, why


def test_types_union_target_rejects_when_no_variant_matches() -> None:
    target = TopoType(kind="union", variants=(TopoType(kind="integer"), TopoType(kind="boolean")))
    ok, why = STRING.is_assignable_to(target)
    assert not ok
    assert "no variant" in why


def test_types_object_requires_declared_required_field() -> None:
    src = TopoType(kind="object", fields={"a": STRING})
    dst = TopoType(kind="object", fields={"a": STRING, "b": STRING}, required=("b",))
    ok, why = src.is_assignable_to(dst)
    assert not ok
    assert "'b'" in why


def test_types_map_is_covariant_in_value_type() -> None:
    src = TopoType(kind="map", value_type=TopoType(kind="integer"))
    dst = TopoType(kind="map", value_type=NUMBER)
    ok, why = src.is_assignable_to(dst)
    assert ok, why


# --- model shape guards -------------------------------------------------------


def test_types_array_requires_items() -> None:
    with pytest.raises(ValidationError, match="array type requires 'items'"):
        TopoType(kind="array")


def test_types_object_requires_at_least_one_field() -> None:
    with pytest.raises(ValidationError, match="object type requires at least one field"):
        TopoType(kind="object")


def test_types_object_required_names_must_exist_in_fields() -> None:
    with pytest.raises(ValidationError, match="required names not in fields"):
        TopoType(kind="object", fields={"a": STRING}, required=("b",))


def test_types_enum_requires_two_values() -> None:
    with pytest.raises(ValidationError, match="enum type requires at least two values"):
        TopoType(kind="enum", values=("a",))


def test_types_union_requires_two_variants() -> None:
    with pytest.raises(ValidationError, match="union type requires at least two variants"):
        TopoType(kind="union", variants=(STRING,))


def test_types_map_requires_value_type() -> None:
    with pytest.raises(ValidationError, match="map type requires 'value_type'"):
        TopoType(kind="map")


def test_types_are_frozen_and_forbid_extra_fields() -> None:
    with pytest.raises(ValidationError):
        TopoType(kind="string", unknown=1)
    with pytest.raises(ValidationError):
        STRING.kind = "number"
