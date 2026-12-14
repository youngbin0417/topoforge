"""Track B output schema: real-time incident triage (SPEC §8.2).

The 12 cause codes are the label space of the benchmark *and* of the output enum, so a wrong
cause is a schema-legal answer that the scorer can still count. Nothing here calls a model.
"""

from __future__ import annotations

from ...ir.types import TopoType

SEVERITIES = ("P1", "P2", "P3", "P4")

CAUSE_CODES = (
    "disk_full",
    "oom",
    "db_conn_exhausted",
    "cert_expiry",
    "dns",
    "latency_spike",
    "error_rate_spike",
    "cpu_throttle",
    "queue_backlog",
    "deploy_regression",
    "rate_limit",
    "dependency_down",
)

SERVICES = (
    "checkout-api",
    "payments-api",
    "search-api",
    "notification-worker",
    "identity-gateway",
)

# SPEC §8.2: an incident prototype pairs two causes that look alike from the alert alone
# (both raise the same symptom), so the logs and metrics have to decide.
PROTOTYPES: dict[str, tuple[str, str]] = {
    "saturation": ("disk_full", "cpu_throttle"),
    "memory": ("oom", "db_conn_exhausted"),
    "network": ("dns", "latency_spike"),
    "security": ("cert_expiry", "rate_limit"),
    "deploy": ("deploy_regression", "error_rate_spike"),
    "capacity": ("queue_backlog", "dependency_down"),
}

SEVERITY_TYPE = TopoType(kind="enum", values=SEVERITIES)
CAUSE_CODE_TYPE = TopoType(kind="enum", values=CAUSE_CODES)

INCIDENT_TRIAGE = TopoType(
    kind="object",
    required=(
        "severity",
        "service",
        "cause_code",
        "runbook_id",
        "first_actions",
        "needs_human",
        "confidence",
    ),
    fields={
        "severity": SEVERITY_TYPE,
        "service": TopoType(kind="string", description="Service named by the alert."),
        "cause_code": CAUSE_CODE_TYPE,
        "runbook_id": TopoType(
            kind="string", description="Id of the one runbook to follow, e.g. rb-02-07."
        ),
        "first_actions": TopoType(
            kind="array",
            items=TopoType(kind="string"),
            description="At most three concrete actions, most urgent first.",
        ),
        "needs_human": TopoType(kind="boolean", description="True when a human must be paged."),
        "confidence": TopoType(kind="number", description="0..1 confidence in the cause."),
    },
)


def gold_runbook_id(service: str, cause: str) -> str:
    """The one runbook an operator should open for ``(service, cause)``.

    Ids are ``rb-<service index>-<cause index>``; the five benchmark services hold indexes 0-4,
    which is what ``runbooks.build_corpus`` emits for them too.
    """
    service_index = SERVICES.index(service)
    cause_index = CAUSE_CODES.index(cause)
    return f"rb-{service_index:04d}-{cause_index:02d}"


__all__ = [
    "CAUSE_CODES",
    "CAUSE_CODE_TYPE",
    "INCIDENT_TRIAGE",
    "PROTOTYPES",
    "SERVICES",
    "SEVERITIES",
    "SEVERITY_TYPE",
    "gold_runbook_id",
]
