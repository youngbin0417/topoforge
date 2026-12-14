"""Decidable type lattice for the TopoForge IR.

`TopoType` is a strict subset of JSON Schema. Compatibility between ports is decided
statically by `is_assignable_to`; JSON Schema is generated only when emitting code or
provider requests. `ir/` stays pure: stdlib + pydantic only.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TypeKind = Literal[
    "any",
    "null",
    "boolean",
    "integer",
    "number",
    "string",
    "array",
    "object",
    "enum",
    "union",
    "map",
]


class TopoType(BaseModel):
    """A decidable subset of JSON Schema, used as the compile-time type lattice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: TypeKind
    items: TopoType | None = None
    fields: dict[str, TopoType] = Field(default_factory=dict)
    required: tuple[str, ...] = ()
    open: bool = False
    values: tuple[str | int | float | bool, ...] = ()
    variants: tuple[TopoType, ...] = ()
    value_type: TopoType | None = None
    description: str = ""

    @model_validator(mode="after")
    def _check_shape(self) -> TopoType:
        if self.kind == "array" and self.items is None:
            raise ValueError("array type requires 'items'")
        if self.kind == "object":
            if not self.fields:
                raise ValueError("object type requires at least one field")
            missing = set(self.required) - set(self.fields)
            if missing:
                raise ValueError(f"required names not in fields: {sorted(missing)}")
        if self.kind == "enum" and len(self.values) < 2:
            raise ValueError("enum type requires at least two values")
        if self.kind == "union" and len(self.variants) < 2:
            raise ValueError("union type requires at least two variants")
        if self.kind == "map" and self.value_type is None:
            raise ValueError("map type requires 'value_type'")
        return self

    def to_json_schema(self) -> dict[str, Any]:
        """Emit Draft 2020-12 JSON Schema for the portable subset."""
        match self.kind:
            case "any":
                return {}
            case "null" | "boolean" | "integer" | "number" | "string":
                return {"type": self.kind}
            case "enum":
                kinds = {type(v).__name__ for v in self.values}
                types = {
                    "str": "string",
                    "int": "integer",
                    "float": "number",
                    "bool": "boolean",
                }
                js_type = types[next(iter(kinds))] if len(kinds) == 1 else None
                schema: dict[str, Any] = {"enum": list(self.values)}
                if js_type:
                    schema["type"] = js_type
                return schema
            case "array":
                assert self.items is not None
                return {"type": "array", "items": self.items.to_json_schema()}
            case "object":
                return {
                    "type": "object",
                    "properties": {k: v.to_json_schema() for k, v in self.fields.items()},
                    "required": list(self.required),
                    "additionalProperties": self.open,
                }
            case "map":
                assert self.value_type is not None
                return {"type": "object", "additionalProperties": self.value_type.to_json_schema()}
            case "union":
                return {"anyOf": [v.to_json_schema() for v in self.variants]}
            case _:  # pragma: no cover - TypeKind is exhaustive; guarded for future kinds
                raise AssertionError(f"unhandled kind {self.kind}")

    def is_assignable_to(self, target: TopoType) -> tuple[bool, str]:
        """Static subtyping: can a value of `self` be used where `target` is expected?"""
        return _assignable(self, target)


def _assignable(src: TopoType, dst: TopoType) -> tuple[bool, str]:
    if dst.kind == "any":
        return True, ""
    if src.kind == "any":
        return False, (
            "source is 'any' and target is narrower (V-05 widening); "
            "declare output_schema on the producer node"
        )
    if src.kind == "union":
        for v in src.variants:
            ok, why = _assignable(v, dst)
            if not ok:
                return False, f"union variant not assignable to {dst.kind}: {why}"
        return True, ""
    if dst.kind == "union":
        for v in dst.variants:
            ok, _ = _assignable(src, v)
            if ok:
                return True, ""
        return False, f"{src.kind} matches no variant of target union"
    if src.kind == "enum":
        if dst.kind == "enum":
            extra = [v for v in src.values if v not in dst.values]
            if extra:
                return False, (
                    f"enum value(s) {extra!r} not allowed by target (V-05 narrowing); "
                    "widen the target enum or narrow the source"
                )
            return True, ""
        allowed: dict[str, type | tuple[type, ...]] = {
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
        }
        want = allowed.get(dst.kind)
        if want is None:
            return False, f"enum is not assignable to {dst.kind}"
        bad = [
            v
            for v in src.values
            if not isinstance(v, want) or (isinstance(v, bool) != (dst.kind == "boolean"))
        ]
        if bad:
            return False, f"enum value(s) {bad!r} are not {dst.kind}"
        return True, ""
    if dst.kind == "enum":
        return False, "non-enum source cannot satisfy enum target (V-05)"
    if src.kind == "integer" and dst.kind == "number":
        return True, ""
    if src.kind == "array" and dst.kind == "array":
        assert src.items is not None and dst.items is not None
        return _assignable(src.items, dst.items)
    if src.kind == "map" and dst.kind == "map":
        assert src.value_type is not None and dst.value_type is not None
        return _assignable(src.value_type, dst.value_type)
    if src.kind == "object" and dst.kind == "object":
        for name in dst.required:
            if name not in src.fields:
                return False, f"required field '{name}' missing on source"
            ok, why = _assignable(src.fields[name], dst.fields[name])
            if not ok:
                return False, f"field '{name}': {why}"
        extra = sorted(set(src.fields) - set(dst.fields))
        if extra and not dst.open:
            return False, (
                f"extra field(s) {extra} not permitted by closed target (V-05); "
                "set open=true on the target or drop the extra field"
            )
        return True, ""
    if src.kind == dst.kind:
        return True, ""
    return False, f"{src.kind} is not assignable to {dst.kind} (V-05)"


ANY = TopoType(kind="any")
STRING = TopoType(kind="string")
NUMBER = TopoType(kind="number")
BOOLEAN = TopoType(kind="boolean")


__all__ = [
    "ANY",
    "BOOLEAN",
    "NUMBER",
    "STRING",
    "TopoType",
    "TypeKind",
]
