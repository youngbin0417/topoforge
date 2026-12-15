"""Run configuration: ``topoforge.toml`` and its defaults (SPEC §9.1).

``provider_mode`` defaults to ``"fixture"`` here on purpose: an accidental real-provider run
spends money, and the SPEC's example file says ``"real"`` only because that is what a benchmark
run looks like. Pass ``--provider-mode real`` (and the keys in ``.env``) when you mean it.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .benchmarks.track_a.scoring import TRACK_A_SLA_VALUES
from .benchmarks.track_b.scoring import TRACK_B_SLA_VALUES
from .eval.metrics import FitnessWeights, ProviderMode, SlaSpec

Objective = Literal["cost", "latency", "balanced"]


class RunSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    track: str = "a"
    seed: int = 7
    generations: int = Field(default=20, ge=0, le=500)
    population: int = Field(default=16, ge=2, le=512)
    offspring: int = Field(default=32, ge=1, le=2048)
    max_item_evals: int = Field(default=40_000, ge=1)
    max_usd: float = Field(default=8.0, gt=0)
    max_usd_per_generation: float = Field(default=1.0, gt=0)
    concurrency: int = Field(default=8, ge=1, le=64)
    deadline_ms: int = Field(default=30_000, ge=100)
    provider_mode: ProviderMode = "fixture"
    # Subprocess isolation for evaluation (SPEC §5.7). Off by default: it costs a process per
    # item and the fixture provider is already deterministic.
    sandbox: bool = False


class DatasetSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    split: str = "dev"
    path: str | None = None


class AshaSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    rungs: tuple[float, ...] = (0.1, 0.3, 1.0)
    eta: int = Field(default=3, ge=2, le=16)
    k_min: int = Field(default=20, ge=1)
    finalists: int = Field(default=3, ge=1)
    repeats: int = Field(default=1, ge=1, le=10)


class ArchiveSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cost_bins: int = Field(default=8, ge=1, le=64)
    latency_bins: int = Field(default=8, ge=1, le=64)
    calibrate: bool = True


class MutationSection(BaseModel):
    """Operator weights (SPEC §5.6: S:R:C = 6:5:2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    structural: float = Field(default=6.0, ge=0)
    reflective: float = Field(default=5.0, ge=0)
    crossover: float = Field(default=2.0, ge=0)
    max_nodes: int = Field(default=12, ge=2, le=64)
    max_prompt_growth: float = Field(default=0.2, ge=0)
    max_attempts: int = Field(default=8, ge=1, le=64)


class DiversitySection(BaseModel):
    """Behavioural probe: what a generation spends to keep its candidates apart (SPEC §5.6).

    ``probe_items`` items are run per candidate to fingerprint it; candidates with an identical
    fingerprint collapse to one representative. ``probe_items = 0`` turns the step off and
    restores the pre-diversity behaviour (every structurally distinct mutant is evaluated).
    ``width_factor`` is how many structures a generation generates per candidate slot before the
    probe narrows them, so a wider generation costs probe items, not rung evaluations.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    probe_items: int = Field(default=8, ge=0, le=120)
    width_factor: float = Field(default=2.0, ge=1.0, le=16.0)
    width_min: int = Field(default=8, ge=2, le=512)

    def width_for(self, slots: int) -> int:
        """How many structures to generate for ``slots`` candidate slots.

        With the probe off there is nothing to narrow, so the walk is exactly as wide as the
        slots — widening it would only fill the ``seen`` set with candidates that are never
        evaluated, and a later generation then cannot produce them.
        """
        if self.probe_items <= 0:
            return slots
        return max(self.width_min, max(slots, round(slots * self.width_factor)))


class EvolutionSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    elitism: int = Field(default=2, ge=0)
    tournament_k: int = Field(default=3, ge=1)
    patience: int = Field(default=5, ge=1)
    improvement_epsilon: float = Field(default=1e-3, ge=0)


class EmitSection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    out: str = "build/track_a"
    objective: Objective = "balanced"


class RunConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run: RunSection = Field(default_factory=RunSection)
    sla: SlaSpec = Field(default_factory=SlaSpec)
    dataset: DatasetSection = Field(default_factory=DatasetSection)
    asha: AshaSection = Field(default_factory=AshaSection)
    archive: ArchiveSection = Field(default_factory=ArchiveSection)
    mutation: MutationSection = Field(default_factory=MutationSection)
    diversity: DiversitySection = Field(default_factory=DiversitySection)
    evolution: EvolutionSection = Field(default_factory=EvolutionSection)
    fitness: FitnessWeights = Field(default_factory=FitnessWeights)
    emit: EmitSection = Field(default_factory=EmitSection)

    @classmethod
    def for_track(cls, track: str = "a") -> RunConfig:
        """Defaults for one track: its SLA, its latency budget and its emit directory.

        The SLA numbers live with the benchmark (``track_*/scoring.py``); this module only turns
        them into the spec, so ``config`` never has to import ``evolution``.
        """
        values = TRACK_B_SLA_VALUES if track == "b" else TRACK_A_SLA_VALUES
        if track not in ("a", "b"):
            raise KeyError(f"unknown track '{track}' (have ['a', 'b'])")
        return cls(
            run=RunSection(track=track, deadline_ms=8_600 if track == "b" else 30_000),
            sla=SlaSpec(
                min_pass_rate=values["min_pass_rate"],
                max_p95_latency_ms=int(values["max_p95_latency_ms"]),
                max_cost_usd_per_run=values["max_cost_usd_per_run"],
                max_schema_violation_rate=values["max_schema_violation_rate"],
            ),
            emit=EmitSection(out=f"build/track_{track}"),
        )

    @classmethod
    def load(cls, path: str | Path | None = None) -> RunConfig:
        """Read a TOML file; without one, the defaults above."""
        if path is None:
            return cls()
        payload: dict[str, Any] = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(payload)

    def with_run(self, **overrides: object) -> RunConfig:
        merged = {**self.run.model_dump(), **overrides}
        return self.model_copy(update={"run": RunSection.model_validate(merged)})

    def as_toml_document(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


__all__ = [
    "ArchiveSection",
    "AshaSection",
    "DatasetSection",
    "DiversitySection",
    "EmitSection",
    "EvolutionSection",
    "MutationSection",
    "Objective",
    "RunConfig",
    "RunSection",
]
