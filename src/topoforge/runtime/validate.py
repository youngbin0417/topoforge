"""Validation of the closed JSON Schema subset emitted by ``TopoType.to_json_schema``.

Emitted services cannot import TopoForge, and adding ``jsonschema`` would widen the emitted
dependency set for a subset that is closed by construction. So the subset is validated here:
``type``, ``enum``, ``anyOf``, ``items``, ``properties``, ``required``,
``additionalProperties`` (bool or schema).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ValidationOutcome:
    ok: bool
    errors: tuple[str, ...] = ()

    def raise_for_errors(self) -> None:
        if not self.ok:
            from .deadline import SchemaViolationError

            raise SchemaViolationError("; ".join(self.errors))


def _type_matches(declared: str, value: Any) -> bool:
    if declared == "object":
        return isinstance(value, Mapping)
    if declared == "array":
        return isinstance(value, list)
    if declared == "string":
        return isinstance(value, str)
    if declared == "boolean":
        return isinstance(value, bool)
    if declared == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if declared == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared == "null":
        return value is None
    return True


def validate_instance(schema: Mapping[str, Any] | None, value: Any) -> ValidationOutcome:
    """Validate ``value`` against a schema dict produced by ``TopoType.to_json_schema``."""
    errors: list[str] = []

    def walk(node: Any, current: Any, path: str) -> None:
        if not isinstance(node, Mapping) or not node:
            return
        if "anyOf" in node:
            branch_errors: list[list[str]] = []
            for branch in node["anyOf"]:
                before = len(errors)
                walk(branch, current, path)
                branch_errors.append(errors[before:])
                del errors[before:]
                if not branch_errors[-1]:
                    return
            errors.append(f"{path}: no anyOf branch matched")
            return
        if "enum" in node and current not in node["enum"]:
            errors.append(f"{path}: {current!r} is not one of {node['enum']!r}")
            return
        declared = node.get("type")
        if declared is not None and not _type_matches(str(declared), current):
            errors.append(f"{path}: expected {declared}, got {type(current).__name__}")
            return
        if isinstance(current, list) and "items" in node:
            for index, item in enumerate(current):
                walk(node["items"], item, f"{path}[{index}]")
            return
        if isinstance(current, Mapping):
            properties = node.get("properties", {})
            for required in node.get("required", []):
                if required not in current:
                    errors.append(f"{path}.{required}: required field missing")
            for key, sub in properties.items():
                if key in current:
                    walk(sub, current[key], f"{path}.{key}")
            extra = sorted(key for key in current if key not in properties)
            additional = node.get("additionalProperties", True)
            if extra and additional is False:
                errors.append(f"{path}: additional properties not allowed {extra}")
            elif extra and isinstance(additional, Mapping):
                for key in extra:
                    walk(additional, current[key], f"{path}.{key}")

    walk(schema, value, "$")
    return ValidationOutcome(ok=not errors, errors=tuple(errors))


__all__ = ["ValidationOutcome", "validate_instance"]
