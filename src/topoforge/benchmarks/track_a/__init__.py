"""Track A: financial/compliance document extraction and verification (SPEC §8.1)."""

from __future__ import annotations

from .dataset import load_golden, load_split
from .schema import LOAN_EXTRACTION
from .scoring import TRACK_A, TrackA, score_item

__all__ = [
    "LOAN_EXTRACTION",
    "TRACK_A",
    "TrackA",
    "load_golden",
    "load_split",
    "score_item",
]
