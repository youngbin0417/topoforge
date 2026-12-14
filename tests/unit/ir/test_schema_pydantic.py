"""`TopoType` → pydantic models and static source (SPEC §4.8)."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest
from pydantic import RootModel, ValidationError

from topoforge.ir.schema import (
    render_pydantic_source,
    render_schema_module,
    to_pydantic_model,
    validate_json,
    validate_value,
)
from topoforge.ir.types import ANY, NUMBER, STRING, TopoType

LOAN = TopoType(
    kind="object",
    required=("doc_type", "total"),
    fields={
        "doc_type": TopoType(kind="enum", values=("invoice", "contract")),
        "total": TopoType(kind="number", description="Amount"),
        "borrower": TopoType(
            kind="object", required=("name",), fields={"name": STRING, "reg-no": STRING}
        ),
        "tags": TopoType(kind="array", items=STRING),
        "meta": TopoType(kind="map", value_type=NUMBER),
        "extra": TopoType(kind="union", variants=(NUMBER, STRING)),
    },
)


def test_model_validates_nested_object_and_optional_fields() -> None:
    model = to_pydantic_model(LOAN, "Loan")
    value = model.model_validate(
        {"doc_type": "invoice", "total": 1.5, "borrower": {"name": "x", "reg-no": "1"}}
    )
    dumped = value.model_dump()
    assert dumped["total"] == 1.5
    assert dumped["borrower"] == {"name": "x", "reg_no": "1"}
    assert dumped["tags"] is None


def test_model_rejects_bad_enum_and_extra_field() -> None:
    model = to_pydantic_model(LOAN, "Loan")
    with pytest.raises(ValidationError):
        model.model_validate({"doc_type": "receipt", "total": 1, "borrower": {"name": "x"}})
    with pytest.raises(ValidationError):
        model.model_validate(
            {"doc_type": "invoice", "total": 1, "borrower": {"name": "x"}, "surprise": 1}
        )


def test_open_object_allows_extra_fields() -> None:
    open_type = TopoType(kind="object", fields={"a": STRING}, open=True)
    model = to_pydantic_model(open_type, "Open")
    dumped = model.model_validate({"a": "x", "b": 1}).model_dump()
    assert dumped == {"a": "x", "b": 1}


def test_non_object_root_uses_root_model() -> None:
    model = to_pydantic_model(TopoType(kind="array", items=NUMBER), "Numbers")
    assert issubclass(model, RootModel)
    assert model.model_validate([1, 2]).root == [1, 2]


def test_any_root_accepts_anything() -> None:
    model = to_pydantic_model(ANY, "Anything")
    assert model.model_validate({"x": [1]}).root == {"x": [1]}


def test_validate_value_reports_field_paths() -> None:
    outcome = validate_value(LOAN, {"doc_type": "invoice", "total": "not-a-number"})
    assert not outcome.ok
    assert any("total" in error for error in outcome.errors)


def test_validate_json_round_trip() -> None:
    good = validate_json(LOAN, '{"doc_type": "contract", "total": 2, "borrower": {"name": "y"}}')
    assert good.ok
    bad = validate_json(LOAN, '{"doc_type": "contract"}')
    assert not bad.ok


def test_aliases_are_used_for_non_identifier_field_names() -> None:
    model = to_pydantic_model(LOAN, "Loan")
    with pytest.raises(ValidationError):
        # populate_by_name accepts the identifier form too, but the alias must exist.
        model.model_validate({"doc_type": "invoice", "total": 1, "borrower": {"nope": 1}})


_IMPORT_HEADER = (
    "from __future__ import annotations\n"
    "from typing import Any, Literal\n"
    "from pydantic import BaseModel, ConfigDict, Field, RootModel\n"
)


def _exec_module(source: str, name: str) -> types.ModuleType:
    """Exec a rendered module body (render_pydantic_source emits classes, not imports)."""
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(_IMPORT_HEADER + source, f"<{name}>", "exec"), module.__dict__)
    return module


def test_rendered_source_builds_working_classes() -> None:
    source, root_name = render_pydantic_source(LOAN, "LoanOutput")
    module = _exec_module(source, "test_rendered_loan")
    model = getattr(module, root_name)
    value = model.model_validate(
        {"doc_type": "invoice", "total": 3.0, "borrower": {"name": "z", "reg-no": "2"}}
    )
    assert value.total == 3.0
    sys.modules.pop("test_rendered_loan", None)


def _exec_without_header(source: str, name: str) -> types.ModuleType:
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(source, f"<{name}>", "exec"), module.__dict__)
    return module


def test_render_schema_module_imports_only_what_it_uses() -> None:
    source, names = render_schema_module(
        {"Only": TopoType(kind="object", required=("a",), fields={"a": STRING})}
    )
    assert names == {"Only": "Only"}
    assert "from typing import Literal" not in source
    assert "RootModel" not in source
    assert "Field" not in source
    module = _exec_without_header(source, "test_rendered_only")
    assert module.Only.model_validate({"a": "x"}).a == "x"
    sys.modules.pop("test_rendered_only", None)


def test_render_schema_module_includes_root_model_for_array_root() -> None:
    source, names = render_schema_module({"Ids": TopoType(kind="array", items=STRING)})
    assert names == {"Ids": "IdsRoot"}
    assert "RootModel" in source
    module = _exec_without_header(source, "test_rendered_ids")
    assert module.IdsRoot.model_validate(["a"]).root == ["a"]
    sys.modules.pop("test_rendered_ids", None)


def test_rendered_source_preserves_descriptions() -> None:
    source, _ = render_pydantic_source(LOAN, "Described")
    assert "description='Amount'" in source or 'description="Amount"' in source


def test_object_field_names_are_sanitized_with_alias() -> None:
    tricky = TopoType(
        kind="object",
        required=("class", "with space"),
        fields={"class": STRING, "with space": NUMBER},
    )
    module = _exec_module(
        render_pydantic_source(tricky, "Tricky")[0],
        "test_rendered_tricky",
    )
    model = module.Tricky
    dumped = model.model_validate({"class": "x", "with space": 1}).model_dump()
    assert dumped == {"class_": "x", "with_space": 1}
    sys.modules.pop("test_rendered_tricky", None)


def test_rendered_source_is_deterministic() -> None:
    first, _ = render_schema_module(
        {"LoanOutput": LOAN, "Ids": TopoType(kind="array", items=STRING)}
    )
    second, _ = render_schema_module(
        {"LoanOutput": LOAN, "Ids": TopoType(kind="array", items=STRING)}
    )
    assert first == second
    assert Any is not None
