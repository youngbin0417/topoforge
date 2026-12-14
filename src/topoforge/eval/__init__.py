"""Evaluation: dataset → sandboxed run → score → metrics → ASHA.

It runs a genome and accounts for what happened. It never modifies one (N-6) and it never
turns a failure into a pass (AGENTS §6.3).
"""

from __future__ import annotations

from .budget import BudgetGuard
from .cache import EvalCache
from .dataset import dataset_sha256, item_payload, load_dataset
from .metrics import (
    FitnessWeights,
    Metrics,
    ProviderMode,
    SlaSpec,
    fitness,
    percentile,
    sla_ok,
)
from .results import ItemResult
from .runner import EvaluationResult, Evaluator, aggregate
from .scheduler import AshaResult, run_asha, rung_subsets, select_best

__all__ = [
    "AshaResult",
    "BudgetGuard",
    "EvalCache",
    "EvaluationResult",
    "Evaluator",
    "FitnessWeights",
    "ItemResult",
    "Metrics",
    "ProviderMode",
    "SlaSpec",
    "aggregate",
    "dataset_sha256",
    "fitness",
    "item_payload",
    "load_dataset",
    "percentile",
    "run_asha",
    "rung_subsets",
    "select_best",
    "sla_ok",
]
