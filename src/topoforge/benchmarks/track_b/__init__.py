"""Track B — real-time incident triage (SPEC §8.2).

Import ``TRACK_B`` for the benchmark object, ``TRACK_B_SLA`` for its budget, and
``runbook_search_tool`` for the tool a genome's ``tool`` node calls.
"""

from __future__ import annotations

from . import dataset, runbooks, schema, scoring
from .runbooks import runbook_search_tool
from .schema import CAUSE_CODES, INCIDENT_TRIAGE, SERVICES, SEVERITIES
from .scoring import TRACK_B, TRACK_B_SLA_VALUES, TRACK_B_TARGETS, summarize

__all__ = [
    "CAUSE_CODES",
    "INCIDENT_TRIAGE",
    "SERVICES",
    "SEVERITIES",
    "TRACK_B",
    "TRACK_B_SLA_VALUES",
    "TRACK_B_TARGETS",
    "dataset",
    "runbook_search_tool",
    "runbooks",
    "schema",
    "scoring",
    "summarize",
]
