"""Runbook corpus and the in-process BM25 search the triage workflow can call (SPEC §8.2).

12,000 documents, generated deterministically from the same vocabulary the synthetic logs use:
a workflow that follows the alert's service and the deciding log line finds the right document
even though 199 near-duplicates share its symptom words. No network, no provider, no disk — the
tool a Track B genome calls lives in this module.

The corpus is synthetic (D-2): every title and step is a template, no customer runbook is here.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .schema import CAUSE_CODES, SERVICES

SERVICES_IN_CORPUS = 1_000  # 1,000 services x 12 causes = 12,000 documents
DOCS_PER_SERVICE = len(CAUSE_CODES)
_TOKEN = re.compile(r"[a-z0-9_./-]+")

# Vocabulary shared by the docs and the generated logs: this is what makes the corpus findable.
CAUSE_TERMS: dict[str, tuple[str, ...]] = {
    "disk_full": ("disk", "space", "inode", "write", "var/lib", "no space left on device"),
    "oom": ("memory", "oom", "killed", "rss", "heap", "out of memory"),
    "db_conn_exhausted": ("connection", "pool", "postgres", "too many clients", "acquire"),
    "cert_expiry": ("certificate", "tls", "handshake", "expired", "x509"),
    "dns": ("dns", "resolve", "nxdomain", "nameserver", "lookup"),
    "latency_spike": ("latency", "p99", "slow", "timeout", "upstream"),
    "error_rate_spike": ("5xx", "error", "exception", "traceback", "stack"),
    "cpu_throttle": ("cpu", "throttle", "cfs", "quota", "runqueue"),
    "queue_backlog": ("queue", "backlog", "consumer", "lag", "partitions"),
    "deploy_regression": ("deploy", "rollout", "revision", "regression", "canary"),
    "rate_limit": ("429", "rate", "limit", "quota", "retry"),
    "dependency_down": ("dependency", "upstream", "unavailable", "circuit", "refused"),
}

_STEPS: tuple[str, ...] = (
    "1. Confirm the signal on the dashboard for the affected service.",
    "2. Open the runbook owner's channel and page the on-call if severity is P1 or P2.",
    "3. Check the last deployment window before touching capacity.",
    "4. Mitigate with the documented lever, then verify the error rate returns to baseline.",
    "5. Write the incident summary and link this runbook id.",
)


@dataclass(frozen=True)
class Runbook:
    runbook_id: str
    service: str
    cause: str
    title: str
    body: str

    @property
    def text(self) -> str:
        return f"{self.title} {self.body}"


def _tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def corpus_services() -> tuple[str, ...]:
    """The five benchmark services first (so their ids are stable), then filler services.

    Every service owns exactly one runbook per cause. The filler services are what makes the
    choice non-trivial: they share the cause vocabulary but not the service name, so a query has
    to carry both to land on the right document.
    """
    filler = tuple(f"svc-{index:04d}" for index in range(len(SERVICES), SERVICES_IN_CORPUS))
    return (*SERVICES, *filler)


def build_corpus() -> tuple[Runbook, ...]:
    """The deterministically generated corpus, ordered by id."""
    docs: list[Runbook] = []
    for service_index, service in enumerate(corpus_services()):
        for cause in CAUSE_CODES:
            runbook_id = f"rb-{service_index:04d}-{CAUSE_CODES.index(cause):02d}"
            terms = " ".join(CAUSE_TERMS[cause])
            title = f"{service} {cause.replace('_', ' ')} runbook"
            body = (
                f"Service {service}. Signal words: {terms}. "
                f"Page the {service} owner. {_STEPS[service_index % len(_STEPS)]} "
                f"Escalate to platform on-call when the {cause.split('_')[0]} signal persists."
            )
            docs.append(
                Runbook(
                    runbook_id=runbook_id,
                    service=service,
                    cause=cause,
                    title=title,
                    body=body,
                )
            )
    return tuple(sorted(docs, key=lambda doc: doc.runbook_id))


@dataclass(frozen=True)
class RunbookIndex:
    """BM25 index over the corpus (k1=1.2, b=0.75), ties broken by runbook id."""

    docs: tuple[Runbook, ...]
    postings: dict[str, tuple[int, ...]]
    lengths: tuple[int, ...]

    @classmethod
    def build(cls, docs: tuple[Runbook, ...] | None = None) -> RunbookIndex:
        corpus = build_corpus() if docs is None else docs
        postings: dict[str, list[int]] = {}
        lengths: list[int] = []
        for index, doc in enumerate(corpus):
            tokens = _tokenize(doc.text)
            lengths.append(len(tokens))
            for term in sorted(set(tokens)):
                postings.setdefault(term, []).append(index)
        return cls(
            docs=corpus,
            postings={term: tuple(ids) for term, ids in postings.items()},
            lengths=tuple(lengths),
        )

    def search(self, query: str, *, k: int = 3) -> list[tuple[Runbook, float]]:
        terms = _tokenize(query)
        if not terms or not self.docs:
            return []
        average = sum(self.lengths) / len(self.lengths) or 1.0
        counts = Counter(terms)
        scores: dict[int, float] = {}
        total = len(self.docs)
        for term, frequency in counts.items():
            ids = self.postings.get(term)
            if not ids:
                continue
            idf = math.log(1 + (total - len(ids) + 0.5) / (len(ids) + 0.5))
            for index in ids:
                length = self.lengths[index] or 1
                tf = 1.0  # a document carries a term once or twice; the templates repeat them
                denominator = tf + 1.2 * (1 - 0.75 + 0.75 * length / average)
                scores[index] = scores.get(index, 0.0) + idf * (tf * 2.2 / denominator) * min(
                    frequency, 3
                )
        ranked = sorted(scores.items(), key=lambda pair: (-pair[1], self.docs[pair[0]].runbook_id))
        return [(self.docs[index], score) for index, score in ranked[:k]]


@lru_cache(maxsize=1)
def default_index() -> RunbookIndex:
    """One corpus per process; building it is deterministic and costs no network."""
    return RunbookIndex.build()


def search_runbook(arg: Any) -> dict[str, Any]:
    """Tool body for ``tool`` nodes: the top three runbooks for a free-text query."""
    query = arg if isinstance(arg, str) else " ".join(str(part) for part in [arg])
    if isinstance(arg, dict):
        query = " ".join(f"{key} {value}" for key, value in sorted(arg.items()))
    matches = default_index().search(query, k=3)
    return {
        "matches": [
            {
                "runbook_id": doc.runbook_id,
                "title": doc.title,
                "score": round(score, 4),
                "snippet": doc.body[:160],
            }
            for doc, score in matches
        ]
    }


async def runbook_search_tool(arg: Any) -> dict[str, Any]:
    """Async adapter so the registry ``call_with_retry`` can await it."""
    return search_runbook(arg)


__all__ = [
    "CAUSE_TERMS",
    "DOCS_PER_SERVICE",
    "SERVICES_IN_CORPUS",
    "Runbook",
    "RunbookIndex",
    "build_corpus",
    "corpus_services",
    "default_index",
    "runbook_search_tool",
    "search_runbook",
]
