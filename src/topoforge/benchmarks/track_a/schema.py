"""Track A output schema: financial/compliance document extraction (SPEC §8.1)."""

from __future__ import annotations

from ...ir.types import TopoType

DOC_TYPES = ("loan_application", "financial_statement", "guarantee", "covenant")

RISK_CODES = (
    "collateral_shortfall",
    "covenant_breach",
    "missing_guarantor",
    "currency_mismatch",
    "stale_financials",
    "concentration_risk",
    "unregistered_borrower",
    "related_party_lending",
    "unit_inconsistency",
    "missing_signature",
    "expired_guarantee",
    "undisclosed_liability",
)

DOC_TYPE = TopoType(kind="enum", values=DOC_TYPES)
RISK_CODE = TopoType(kind="enum", values=RISK_CODES)
CURRENCY = TopoType(kind="enum", values=("KRW", "USD"))

BORROWER = TopoType(
    kind="object",
    required=("name", "business_registration_no"),
    fields={
        "name": TopoType(kind="string", description="Legal name of the borrower."),
        "business_registration_no": TopoType(
            kind="string", description="10 digits; hyphens are ignored when comparing."
        ),
        "industry_code": TopoType(kind="string", description="KSIC code, optional."),
    },
)

AMOUNT = TopoType(
    kind="object",
    required=("label", "currency", "value"),
    fields={
        "label": TopoType(kind="string", description="What the amount is, e.g. principal."),
        "currency": CURRENCY,
        "value": TopoType(kind="number"),
        "period": TopoType(kind="string", description="Accounting period, e.g. 2026-Q1."),
    },
)

COVENANT = TopoType(
    kind="object",
    required=("clause_id", "metric", "threshold", "direction"),
    fields={
        "clause_id": TopoType(kind="string"),
        "metric": TopoType(kind="string"),
        "threshold": TopoType(kind="number"),
        "direction": TopoType(kind="enum", values=("max", "min")),
    },
)

EVIDENCE = TopoType(
    kind="object",
    required=("page", "quote"),
    fields={
        "page": TopoType(kind="integer", description="0-based page index."),
        "quote": TopoType(kind="string", description="Exact substring of that page."),
    },
)

RISK_FLAG = TopoType(
    kind="object",
    required=("code", "evidence"),
    fields={"code": RISK_CODE, "evidence": EVIDENCE},
)

LOAN_EXTRACTION = TopoType(
    kind="object",
    required=("doc_type", "borrower", "amounts", "covenants", "risk_flags"),
    fields={
        "doc_type": DOC_TYPE,
        "borrower": BORROWER,
        "amounts": TopoType(kind="array", items=AMOUNT),
        "covenants": TopoType(kind="array", items=COVENANT),
        "risk_flags": TopoType(kind="array", items=RISK_FLAG),
    },
)

__all__ = [
    "AMOUNT",
    "BORROWER",
    "COVENANT",
    "CURRENCY",
    "DOC_TYPE",
    "DOC_TYPES",
    "EVIDENCE",
    "LOAN_EXTRACTION",
    "RISK_CODE",
    "RISK_CODES",
    "RISK_FLAG",
]
