"""Shared benchmark types (SPEC §8.0).

A track is a schema, a dataset and a pure scorer. The scorer never calls a model: if it could,
the benchmark would measure the judge instead of the workflow.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from ...ir.types import TopoType


@dataclass(frozen=True)
class Item:
    item_id: str
    input: dict[str, Any]
    gold: dict[str, Any]
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Assertion:
    name: str
    ok: bool
    expected: Any = None
    got: Any = None
    code: str = ""


@dataclass(frozen=True)
class ItemScore:
    assertions: tuple[Assertion, ...]
    passed: bool
    score: float

    def failed_names(self) -> tuple[str, ...]:
        return tuple(assertion.name for assertion in self.assertions if not assertion.ok)


class BenchTrack(Protocol):
    track_id: str

    def schema(self) -> TopoType: ...

    def score(self, item: Item, output: Mapping[str, Any]) -> ItemScore: ...


__all__ = ["Assertion", "BenchTrack", "Item", "ItemScore"]
