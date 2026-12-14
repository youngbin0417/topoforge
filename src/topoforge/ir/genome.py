"""Genome model: a graph plus the evaluation conditions that travel with it."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .graph import Graph
from .nodes import ModelTier


class Lineage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    generation: int = 0
    parents: tuple[str, ...] = ()
    operators: tuple[str, ...] = ()


def _default_tiers() -> dict[ModelTier, str]:
    return {
        "nano": "gpt-4.1-nano",
        "small": "gpt-4.1-mini",
        "medium": "gpt-4.1",
        "large": "o4-mini",
    }


class ModelPolicy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tiers: dict[ModelTier, str] = Field(default_factory=_default_tiers)


class BudgetSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    max_cost_usd_per_run: float = 0.05
    max_p95_latency_ms: int = 20_000
    max_tokens_per_run: int = 200_000


class TopologyGenome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    schema_version: Literal[1] = 1
    genome_id: str = ""
    graph: Graph
    model_policy: ModelPolicy = Field(default_factory=ModelPolicy)
    budget: BudgetSpec = Field(default_factory=BudgetSpec)
    lineage: Lineage = Field(default_factory=Lineage)

    def content_hash(self) -> str:
        payload = self.model_dump(mode="json", exclude={"genome_id", "lineage"})
        blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def with_id(self) -> TopologyGenome:
        return self.model_copy(update={"genome_id": f"g_{self.content_hash()}"})


__all__ = [
    "BudgetSpec",
    "Lineage",
    "ModelPolicy",
    "TopologyGenome",
]
