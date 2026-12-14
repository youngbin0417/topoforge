"""Track B synthetic incident dataset (SPEC §8.2).

Six incident prototypes x five services, with the cause chosen inside the prototype pair so the
alert alone cannot answer: the deciding evidence is one log line (and the metric shape). Every
item is generated, never collected: no customer log is in this repository (D-2).

``dev`` and ``heldout`` differ in seed *and* in log wording, so a prompt tuned on dev wording is
tested on a surface it has not seen. The generator parameters live in ``meta`` only; the prompt
carries the alert, the logs and the metrics, never the label.

The runbook index is reachable through the ``runbook_search`` tool rather than pasted into the
prompt: 12,000 documents would not fit a 3,000 ms / 2,000-token budget (SPEC §8.2 latency table).
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..common.protocol import Item
from .runbooks import CAUSE_TERMS
from .schema import PROTOTYPES, SERVICES, gold_runbook_id

DATA_DIR = Path(__file__).with_name("data")
DEV_SEED = 20261216
DEV_COUNT = 180
HELDOUT_SEED = 20261217
HELDOUT_COUNT = 120
GOLDEN_SEED = 20261218
GOLDEN_COUNT = 20
LOG_LINES = 200
METRIC_SERIES = (
    "cpu_util",
    "memory_rss_mb",
    "disk_used_pct",
    "latency_p95_ms",
    "error_rate",
    "queue_depth",
)

# The impact line decides severity; the alert never carries it.
IMPACTS: tuple[tuple[str, str], ...] = (
    ("total outage for all customers", "P1"),
    ("checkout failing for most requests", "P1"),
    ("degraded for a subset of requests, retries succeed", "P2"),
    ("elevated errors for one region", "P2"),
    ("slow responses, no failed requests yet", "P3"),
    ("a single tenant reports failures", "P4"),
)
SEVERITY_BY_IMPACT: dict[str, str] = {text: severity for text, severity in IMPACTS}

_PROTO_NAMES = tuple(PROTOTYPES)
_SYMPTOMS: dict[str, str] = {
    "saturation": "ResourceSaturation",
    "memory": "MemoryPressure",
    "network": "NetworkLatency",
    "security": "HandshakeErrors",
    "deploy": "ErrorBudgetBurn",
    "capacity": "QueueGrowth",
}

# Two wordings per cause: heldout uses the second one.
_CAUSE_LINES: dict[str, tuple[str, ...]] = {
    "disk_full": (
        "write /var/lib/pg/data/16384: no space left on device",
        "insufficient free space in /var/lib: write failed, inode table full",
    ),
    "oom": (
        "Out of memory: Killed process 4123 (python3) total-vm:4g, rss:3.9g",
        "memory cgroup limit reached, heap grow attempted 3.8g -> killed",
    ),
    "db_conn_exhausted": (
        "FATAL: too many clients already; could not acquire connection from pool",
        "connection pool exhausted: acquire timeout 5000 ms, postgres clients=200/200",
    ),
    "cert_expiry": (
        "tls handshake failed: x509 certificate expired 2026-12-13",
        "handshake error: certificate expired, client refused connection",
    ),
    "dns": (
        "lookup payments.internal on 10.0.0.2:53: no such host (NXDOMAIN)",
        "dns resolve failed: nameserver timeout, lookup retried 3 times",
    ),
    "latency_spike": (
        "upstream latency p99 2400 ms, request slow, timeout budget 800 ms",
        "slow response: upstream p99 latency 2100 ms, no errors yet",
    ),
    "error_rate_spike": (
        "GET /v1/charge 503: exception in handler, 5xx rate 12%",
        "handler raised exception 5xx: traceback in payment path",
    ),
    "cpu_throttle": (
        "cpu cfs quota throttled: runqueue 14, quota 200000/100000",
        "cpu throttle: 87% of periods throttled, runqueue depth 16",
    ),
    "queue_backlog": (
        "consumer lag 240000 messages, backlog growing on 12 partitions",
        "queue backlog: consumer cannot keep up, lag increasing",
    ),
    "deploy_regression": (
        "canary deploy revision 42: regression detected, error budget burn",
        "rollout revision 43 introduced regression, canary aborted",
    ),
    "rate_limit": (
        "upstream returned 429 rate limit exceeded, retry after 30s",
        "rate limit hit: quota exhausted, 429 from dependency",
    ),
    "dependency_down": (
        "dependency unavailable: circuit open, connection refused by upstream",
        "upstream refused connections; circuit breaker open for dependency",
    ),
}

_NOISE: tuple[str, ...] = (
    "level=info msg=heartbeat latency=2ms",
    'level=info msg="cache hit ratio 0.93"',
    "level=debug msg=healthcheck ok",
    'level=info msg="scheduler tick"',
    'level=info msg="metrics flushed"',
    'level=debug msg="tls session resumed"',
    'level=info msg="config reloaded"',
)


def _metric_value(cause: str, series: str, index: int) -> float:
    """A metric shape that supports one cause without repeating its label."""
    base: dict[str, dict[str, float]] = {
        "disk_full": {"disk_used_pct": 99.2},
        "oom": {"memory_rss_mb": 3_900.0},
        "db_conn_exhausted": {"queue_depth": 180.0},
        "cert_expiry": {"error_rate": 0.08},
        "dns": {"error_rate": 0.11},
        "latency_spike": {"latency_p95_ms": 2_400.0},
        "error_rate_spike": {"error_rate": 0.12},
        "cpu_throttle": {"cpu_util": 0.98},
        "queue_backlog": {"queue_depth": 240_000.0},
        "deploy_regression": {"error_rate": 0.07},
        "rate_limit": {"error_rate": 0.05},
        "dependency_down": {"error_rate": 0.19},
    }
    defaults = {
        "cpu_util": 0.31,
        "memory_rss_mb": 420.0,
        "disk_used_pct": 61.0,
        "latency_p95_ms": 180.0,
        "error_rate": 0.002,
        "queue_depth": 3.0,
    }
    value = base.get(cause, {}).get(series, defaults[series])
    jitter = 1.0 + 0.01 * ((index % 5) - 2) / 10.0
    return round(value * jitter, 3)


def _metrics(cause: str, index: int) -> dict[str, dict[str, float]]:
    summary: dict[str, dict[str, float]] = {}
    for position, series in enumerate(METRIC_SERIES):
        peak = _metric_value(cause, series, index + position)
        summary[series] = {
            "mean": round(peak * 0.82, 3),
            "max": peak,
            "trend": round(0.05 if series in ("error_rate", "queue_depth") else 0.01, 3),
        }
    return summary


def _tags(cause: str, service: str) -> list[str]:
    """Log tags: cause vocabulary mixed with generic noise, in a stable order."""
    tags = [*CAUSE_TERMS[cause][:4], service.split("-")[0], "worker", "request"]
    return tags[:6]


def _logs(
    rng: random.Random, cause: str, service: str, impact: str, *, template_version: int
) -> list[str]:
    deciding = _CAUSE_LINES[cause][template_version % 2]
    lines: list[str] = []
    tags = ",".join(_tags(cause, service))
    for index in range(LOG_LINES - 2):
        noise = _NOISE[rng.randrange(len(_NOISE))]
        lines.append(f"2026-12-14T21:{index // 60:02d}:{index % 60:02d}Z service={service} {noise}")
    lines.insert(7, f"2026-12-14T21:00:07Z service={service} level=error tags={tags} {deciding}")
    lines.append(f'2026-12-14T21:01:00Z service={service} level=error msg="impact: {impact}"')
    return lines


def generate(
    seed: int = DEV_SEED,
    count: int = DEV_COUNT,
    *,
    prefix: str = "b_dev",
    template_version: int = 0,
) -> list[Item]:
    """Build ``count`` deterministic, synthetic Track B items."""
    items: list[Item] = []
    for index in range(count):
        prototype = _PROTO_NAMES[index % len(_PROTO_NAMES)]
        pair = PROTOTYPES[prototype]
        service = SERVICES[(index + seed) % len(SERVICES)]
        cause = pair[(index // len(_PROTO_NAMES) + seed) % len(pair)]
        impact, severity = IMPACTS[(index * 3 + seed) % len(IMPACTS)]
        rng = random.Random(seed * 100_003 + index)
        logs = _logs(rng, cause, service, impact, template_version=template_version)
        alert = {
            "alertname": _SYMPTOMS[prototype],
            "service": service,
            "cluster": f"{service.split('-')[0]}-prod",
            "summary": f"{_SYMPTOMS[prototype]} on {service}",
            "labels": {"team": "sre", "region": ("ap-northeast-2", "us-east-1")[index % 2]},
        }
        gold = {
            "severity": severity,
            "service": service,
            "cause_code": cause,
            "runbook_id": gold_runbook_id(service, cause),
            "needs_human": severity in ("P1", "P2"),
        }
        items.append(
            Item(
                item_id=f"{prefix}_{index + 1:03d}",
                input={
                    "alert": alert,
                    "logs": logs,
                    "metrics": _metrics(cause, index),
                    "instruction": (
                        "Triage the incident. Use the alert, the last 200 log lines and the metric "
                        "summaries; search the runbooks for the one to follow. Answer with the "
                        "schema, at most three first actions."
                    ),
                },
                gold=gold,
                meta={
                    "generator_seed": seed,
                    "template_version": template_version,
                    "prototype": prototype,
                    "index": index,
                    "difficulty": ("easy", "medium", "hard")[index % 3],
                },
            )
        )
    return items


def generate_dev(seed: int = DEV_SEED, count: int = DEV_COUNT) -> list[Item]:
    return generate(seed=seed, count=count, prefix="b_dev", template_version=0)


def generate_heldout(seed: int = HELDOUT_SEED, count: int = HELDOUT_COUNT) -> list[Item]:
    return generate(seed=seed, count=count, prefix="b_held", template_version=1)


def generate_golden(seed: int = GOLDEN_SEED, count: int = GOLDEN_COUNT) -> list[Item]:
    return generate(seed=seed, count=count, prefix="b_gold", template_version=0)


def write_items(path: Path, items: Sequence[Item]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {"item_id": item.item_id, "input": item.input, "gold": item.gold, "meta": item.meta},
            ensure_ascii=False,
            sort_keys=True,
        )
        for item in items
    ]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path


def load_items(path: Path) -> list[Item]:
    items: list[Item] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        payload: dict[str, Any] = json.loads(line)
        items.append(
            Item(
                item_id=str(payload["item_id"]),
                input=dict(payload["input"]),
                gold=dict(payload["gold"]),
                meta=dict(payload.get("meta", {})),
            )
        )
    return items


def load_split(split: str, *, data_dir: Path = DATA_DIR, allow_heldout: bool = False) -> list[Item]:
    """``dev``/``golden`` are generated; ``heldout`` needs the bench command's opt-in."""
    if split == "dev":
        path = data_dir / "dev.jsonl"
        return load_items(path) if path.is_file() else generate_dev()
    if split == "golden":
        path = data_dir / "golden" / "golden_20.jsonl"
        return load_items(path) if path.is_file() else generate_golden()
    if split == "heldout":
        if not allow_heldout:
            raise PermissionError("heldout is only readable from the bench command (SPEC §8.0)")
        path = data_dir / "heldout.jsonl"
        return load_items(path) if path.is_file() else generate_heldout()
    raise FileNotFoundError(f"unknown Track B split '{split}'")


def render_input(item: Item) -> str:
    """The text a Track B workflow reads: alert, the deciding logs, metric summaries."""
    alert = json.dumps(item.input.get("alert", {}), ensure_ascii=False, sort_keys=True)
    logs = item.input.get("logs")
    body = "\n".join(str(line) for line in logs) if isinstance(logs, list) else ""
    metrics = json.dumps(item.input.get("metrics", {}), ensure_ascii=False, sort_keys=True)
    instruction = item.input.get("instruction")
    text = f"alert: {alert}\n\nrecent logs:\n{body}\n\nmetric summaries: {metrics}"
    return f"{text}\n\n{instruction}" if isinstance(instruction, str) else text


__all__ = [
    "DATA_DIR",
    "DEV_COUNT",
    "DEV_SEED",
    "GOLDEN_COUNT",
    "HELDOUT_COUNT",
    "HELDOUT_SEED",
    "IMPACTS",
    "LOG_LINES",
    "METRIC_SERIES",
    "SEVERITY_BY_IMPACT",
    "generate",
    "generate_dev",
    "generate_golden",
    "generate_heldout",
    "load_items",
    "load_split",
    "render_input",
    "write_items",
]
