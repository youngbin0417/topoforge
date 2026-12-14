"""`TopoType` → JSON Schema, pydantic models, and static pydantic source (SPEC §4.8).

Two directions, both pure:

1. ``TopoType.to_json_schema()`` (in :mod:`topoforge.ir.types`) feeds the provider's
   ``response_format`` and the verifier rules.
2. ``to_pydantic_model`` builds a pydantic model at run time for judging values, and
   ``render_pydantic_source`` writes the same model as *static source code* for the emitted
   service. The emitter records source, not a run-time factory, so the delivered code stays
   debuggable.

This module keeps IR purity: stdlib + pydantic only, no I/O, no environment, no clock.
"""

from __future__ import annotations

import keyword
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import reduce
from operator import or_
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from .types import TopoType

_PRIMITIVES: dict[str, Any] = {
    "boolean": bool,
    "integer": int,
    "number": float,
    "string": str,
    "null": type(None),
}


@dataclass(frozen=True)
class ValidationOutcome:
    """Result of judging one JSON value against a ``TopoType``."""

    ok: bool
    errors: tuple[str, ...] = ()
    value: Any = None


def _identifier(name: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_]", "_", name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"f_{cleaned}"
    if keyword.iskeyword(cleaned):
        cleaned = f"{cleaned}_"
    return cleaned


def _class_name(name: str) -> str:
    parts = [p for p in re.split(r"[^0-9A-Za-z]+", name) if p]
    if not parts:
        return "SchemaModel"
    camel = "".join(part[:1].upper() + part[1:] for part in parts)
    if camel[0].isdigit():
        camel = f"M{camel}"
    return camel


def _python_type(topo_type: TopoType, name: str) -> Any:
    """Map a ``TopoType`` to a Python typing expression usable by ``create_model``."""
    if topo_type.kind in _PRIMITIVES:
        return _PRIMITIVES[topo_type.kind]
    if topo_type.kind == "any":
        return Any
    if topo_type.kind == "enum":
        return Literal[topo_type.values]  # reason: a tuple expands to Literal parameters
    if topo_type.kind == "array":
        assert topo_type.items is not None
        return list[_python_type(topo_type.items, f"{name}Item")]  # type: ignore[misc]
    if topo_type.kind == "map":
        assert topo_type.value_type is not None
        return dict[str, _python_type(topo_type.value_type, f"{name}Value")]  # type: ignore[misc]
    if topo_type.kind == "union":
        variants = [_python_type(v, f"{name}Variant") for v in topo_type.variants]
        return reduce(or_, variants)
    if topo_type.kind == "object":
        return _object_model(topo_type, name)
    raise AssertionError(f"unhandled kind {topo_type.kind}")  # pragma: no cover


def _object_model(topo_type: TopoType, name: str) -> type[BaseModel]:
    fields: dict[str, Any] = {}
    for field_name, field_type in topo_type.fields.items():
        identifier = _identifier(field_name)
        kind = _python_type(field_type, f"{name}_{_class_name(field_name)}")
        required = field_name in topo_type.required
        if not required and field_type.kind != "null":
            kind = kind | None
        default: Any = ... if required else None
        field_args: dict[str, Any] = {}
        if identifier != field_name:
            field_args["alias"] = field_name
        if field_type.description:
            field_args["description"] = field_type.description
        if field_args:
            fields[identifier] = (
                kind,
                Field(**{**field_args, "default": default}),
            )
        else:
            fields[identifier] = (kind, default)
    config = ConfigDict(extra="allow" if topo_type.open else "forbid", populate_by_name=True)
    return create_model(_class_name(name), __config__=config, **fields)


def to_pydantic_model(topo_type: TopoType, name: str = "TopoModel") -> type[BaseModel]:
    """Build a pydantic model for ``topo_type``.

    Objects become ``BaseModel`` subclasses; non-object roots become ``RootModel`` wrappers so
    that an array or union root is still a model with ``model_validate``.
    """
    if topo_type.kind == "object":
        return _object_model(topo_type, name)
    from pydantic import RootModel

    root_model: Any = RootModel
    root_type = _python_type(topo_type, name)
    return type(_class_name(f"{name}Root"), (root_model[root_type],), {})


def validate_value(
    topo_type: TopoType, value: Any, *, name: str = "TopoModel"
) -> ValidationOutcome:
    """Judge one already-parsed JSON value against ``topo_type``."""
    model = to_pydantic_model(topo_type, name)
    try:
        model.model_validate(value)
    except ValidationError as exc:
        errors = tuple(
            f"{'.'.join(str(part) for part in err['loc']) or '<root>'}: {err['msg']}"
            for err in exc.errors()
        )
        return ValidationOutcome(ok=False, errors=errors, value=value)
    return ValidationOutcome(ok=True, value=value)


def validate_json(topo_type: TopoType, text: str, *, name: str = "TopoModel") -> ValidationOutcome:
    """Judge a JSON document (string) against ``topo_type``."""
    model = to_pydantic_model(topo_type, name)
    try:
        model.model_validate_json(text)
    except ValidationError as exc:
        errors = tuple(
            f"{'.'.join(str(part) for part in err['loc']) or '<root>'}: {err['msg']}"
            for err in exc.errors()
        )
        return ValidationOutcome(ok=False, errors=errors)
    return ValidationOutcome(ok=True)


@dataclass
class _SourceRenderer:
    """Renders pydantic classes in dependency order (children before parents)."""

    lines: list[str] = field(default_factory=list)
    uses: set[str] = field(default_factory=set)

    def type_expr(self, topo_type: TopoType, name: str) -> str:
        if topo_type.kind in _PRIMITIVES:
            return {
                "boolean": "bool",
                "integer": "int",
                "number": "float",
                "string": "str",
                "null": "None",
            }[topo_type.kind]
        if topo_type.kind == "any":
            self.uses.add("Any")
            return "Any"
        if topo_type.kind == "enum":
            self.uses.add("Literal")
            values = ", ".join(_literal(value) for value in topo_type.values)
            return f"Literal[{values}]"
        if topo_type.kind == "array":
            assert topo_type.items is not None
            return f"list[{self.type_expr(topo_type.items, f'{name}Item')}]"
        if topo_type.kind == "map":
            assert topo_type.value_type is not None
            return f"dict[str, {self.type_expr(topo_type.value_type, f'{name}Value')}]"
        if topo_type.kind == "union":
            parts = [self.type_expr(v, f"{name}Variant") for v in topo_type.variants]
            return " | ".join(parts)
        if topo_type.kind == "object":
            return self.object_class(topo_type, name)
        raise AssertionError(f"unhandled kind {topo_type.kind}")  # pragma: no cover

    def object_class(self, topo_type: TopoType, name: str) -> str:
        self.uses.update({"BaseModel", "ConfigDict"})
        class_name = _class_name(name)
        body: list[str] = [f"class {class_name}(BaseModel):"]
        extra = "allow" if topo_type.open else "forbid"
        body.append(f'    model_config = ConfigDict(extra="{extra}", populate_by_name=True)')
        body.append("")
        for raw_name, field_type in topo_type.fields.items():
            expr = self.type_expr(field_type, f"{class_name}{_class_name(raw_name)}")
            identifier = _identifier(raw_name)
            required = raw_name in topo_type.required
            args: list[str] = []
            if not required:
                expr = f"{expr} | None"
                args.append("default=None")
            if identifier != raw_name:
                args.append(f"alias={raw_name!r}")
            if field_type.description:
                args.append(f"description={field_type.description!r}")
            if field_type.kind == "any" and not args:
                body_line = f"    {identifier}: Any"
            elif args:
                self.uses.add("Field")
                body_line = f"    {identifier}: {expr} = Field({', '.join(args)})"
            else:
                body_line = f"    {identifier}: {expr}"
            body.append(body_line)
        self.lines.extend(body)
        self.lines.append("")
        self.lines.append("")
        return class_name


def _literal(value: str | int | float | bool) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    return repr(value)


def render_pydantic_source(topo_type: TopoType, name: str) -> tuple[str, str]:
    """Render ``topo_type`` as pydantic class source.

    Returns ``(source, root_class_name)``. The source has no imports; the caller owns the
    module header so several models can share one file.
    """
    renderer = _SourceRenderer()
    root = renderer.type_expr(topo_type, name)
    if topo_type.kind != "object":
        renderer.uses.add("RootModel")
        root_name = _class_name(f"{name}Root")
        renderer.lines.append(f"class {root_name}(RootModel[{root}]):")
        renderer.lines.append("    pass")
        renderer.lines.append("")
        renderer.lines.append("")
    else:
        root_name = root
    return "\n".join(renderer.lines).rstrip() + "\n", root_name


def render_schema_module(specs: Mapping[str, TopoType]) -> tuple[str, dict[str, str]]:
    """Render several named types into one module.

    Returns ``(module_source, {name: root_class_name})``.
    """
    renderer = _SourceRenderer()
    renderer.uses.add("Any")  # the emitted module annotates its schema table with Any
    names: dict[str, str] = {}
    for name, topo_type in specs.items():
        root = renderer.type_expr(topo_type, name)
        if topo_type.kind != "object":
            renderer.uses.add("RootModel")
            root_name = _class_name(f"{name}Root")
            renderer.lines.append(f"class {root_name}(RootModel[{root}]):")
            renderer.lines.append("    pass")
            renderer.lines.append("")
            renderer.lines.append("")
            root = root_name
        names[name] = root
    body = "\n".join(renderer.lines).rstrip() + "\n"
    return _module_header(renderer.uses) + "\n" + body, names


def _module_header(uses: set[str]) -> str:
    typing_names = sorted(name for name in ("Any", "Literal") if name in uses)
    pydantic_names = sorted(
        name for name in ("BaseModel", "ConfigDict", "Field", "RootModel") if name in uses
    )
    lines = [
        '"""Generated by TopoForge — do not edit by hand.',
        "",
        "Pydantic models derived from the genome's `TopoType` ports (SPEC §4.8). Editing this file",
        "breaks the emission manifest's `code_hash`.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
    ]
    if typing_names:
        lines.append(f"from typing import {', '.join(typing_names)}")
        lines.append("")
    if pydantic_names:
        lines.append(f"from pydantic import {', '.join(pydantic_names)}")
    lines.append("")
    return "\n".join(lines)


__all__ = [
    "ValidationOutcome",
    "render_pydantic_source",
    "render_schema_module",
    "to_pydantic_model",
    "validate_json",
    "validate_value",
]
