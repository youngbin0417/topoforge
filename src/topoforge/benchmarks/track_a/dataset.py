"""Track A synthetic dataset generator and loader (SPEC §8.1).

The committed golden set is generated, never scraped: public repositories may only carry
synthetic or de-identified data (D-2). Every item records its generator seed in ``meta`` so a
label change can be traced to a generator change (N-13).

``heldout`` is loaded only when the caller passes ``allow_heldout=True``; evolve code never
does (SPEC §8.0).
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from ..common.protocol import Item

DATA_DIR = Path(__file__).with_name("data")
GOLDEN_PATH = DATA_DIR / "golden" / "golden_20.jsonl"
GOLDEN_SEED = 20261214
GOLDEN_COUNT = 20
# The dev split is generated, not committed: the code PR stays free of data, and the items are
# regenerable bit-for-bit from this seed (SPEC §8.1 asks for 120 dev items).
DEV_SEED = 20261215
DEV_COUNT = 120
# The heldout split is generated too (SPEC §8.1 asks for 120 items) and is readable only through
# ``bench``: a different seed means different documents and different labels.
HELDOUT_SEED = 20261219
HELDOUT_COUNT = 120

_BORROWERS: tuple[dict[str, str], ...] = (
    {"name": "(주)한빛물산", "business_registration_no": "123-45-67890", "industry_code": "C25999"},
    {
        "name": "대성정밀 주식회사",
        "business_registration_no": "234-56-78901",
        "industry_code": "C29199",
    },
    {"name": "서해물류(유)", "business_registration_no": "345-67-89012", "industry_code": "H49100"},
    {"name": "노을테크", "business_registration_no": "456-78-90123", "industry_code": "J62010"},
    {
        "name": "가람건설 주식회사",
        "business_registration_no": "567-89-01234",
        "industry_code": "F41220",
    },
)

_DOC_LABELS: dict[str, str] = {
    "loan_application": "여신 신청서",
    "financial_statement": "재무제표",
    "guarantee": "보증서",
    "covenant": "약정서",
}

_AMOUNT_LABELS = ("principal", "interest", "collateral_value", "revenue", "operating_profit")
_CURRENCIES = ("KRW", "USD")


def _format_money(value: float, currency: str) -> str:
    if currency == "KRW":
        return f"{int(value):,}원"
    return f"{value:,.2f}달러"


def generate(
    seed: int = GOLDEN_SEED, count: int = GOLDEN_COUNT, *, prefix: str = "a_gold"
) -> list[Item]:
    """Build ``count`` deterministic, synthetic Track A items."""
    rng = random.Random(seed)
    doc_types = tuple(_DOC_LABELS)
    items: list[Item] = []
    for index in range(count):
        doc_type = doc_types[index % len(doc_types)]
        borrower = _BORROWERS[(index + seed) % len(_BORROWERS)]
        currency = _CURRENCIES[index % len(_CURRENCIES)]
        amount_count = 1 + (index % 3)
        amounts: list[dict[str, Any]] = [
            {
                "label": _AMOUNT_LABELS[(index + offset) % len(_AMOUNT_LABELS)],
                "currency": currency,
                "value": float(10_000 * (index + 1) * (offset + 1)),
                "period": f"2026-Q{(index % 4) + 1}",
            }
            for offset in range(amount_count)
        ]
        covenant_count = index % 3
        covenants: list[dict[str, Any]] = [
            {
                "clause_id": f"{index + 1}.{position + 1}",
                "metric": ("debt_ratio", "interest_coverage", "current_ratio")[position % 3],
                "threshold": float(100 + 50 * position + index),
                "direction": ("max", "min")[position % 2],
            }
            for position in range(covenant_count)
        ]

        page_zero = (
            f"{borrower['name']} (사업자등록번호 {borrower['business_registration_no']}) 는 "
            f"{_DOC_LABELS[doc_type]} 를 제출한다. "
            f"주요 금액은 {_format_money(float(amounts[0]['value']), currency)} 이다."
        )
        covenant_text = (
            "약정 조항: 부채비율은 200% 이하로 유지한다."
            if covenants
            else "별도의 재무 약정은 없다."
        )
        page_one = f"{covenant_text} 특이사항은 아래와 같다."

        risk_count = index % 3
        flag_specs = (
            ("collateral_shortfall", 0, "주요 금액은"),
            ("covenant_breach", 1, "부채비율은 200% 이하"),
            ("missing_signature", 1, "특이사항은 아래와 같다"),
        )[:risk_count]
        risk_flags: list[dict[str, Any]] = []
        pages = [page_zero, page_one]
        for code, page, needle in flag_specs:
            if needle not in pages[page]:
                continue
            risk_flags.append({"code": code, "evidence": {"page": page, "quote": needle}})

        gold = {
            "doc_type": doc_type,
            "borrower": dict(borrower),
            "amounts": amounts,
            "covenants": covenants,
            "risk_flags": risk_flags,
        }
        items.append(
            Item(
                item_id=f"{prefix}_{index + 1:03d}",
                input={
                    "pages": pages,
                    "instruction": "Extract the loan fields. Use only the supplied pages.",
                },
                gold=gold,
                meta={
                    "generator_seed": seed,
                    "index": index,
                    "difficulty": ("easy", "medium", "hard")[index % 3],
                    "rng_draws": rng.randrange(1_000),
                },
            )
        )
    return items


def write_golden(
    path: Path = GOLDEN_PATH, *, seed: int = GOLDEN_SEED, count: int = GOLDEN_COUNT
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {"item_id": item.item_id, "input": item.input, "gold": item.gold, "meta": item.meta},
            ensure_ascii=False,
            sort_keys=True,
        )
        for item in generate(seed=seed, count=count)
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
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


def load_golden() -> list[Item]:
    return load_items(GOLDEN_PATH)


def generate_dev(seed: int = DEV_SEED, count: int = DEV_COUNT) -> list[Item]:
    """The exploration split: 120 synthetic items, identical on every machine."""
    return generate(seed=seed, count=count, prefix="a_dev")


def generate_heldout(seed: int = HELDOUT_SEED, count: int = HELDOUT_COUNT) -> list[Item]:
    """The reporting split: 120 items no evolution run ever sees (SPEC §8.0)."""
    return generate(seed=seed, count=count, prefix="a_held")


def load_split(split: str, *, data_dir: Path = DATA_DIR, allow_heldout: bool = False) -> list[Item]:
    """Load ``dev``/``golden`` or a split file; heldout needs an explicit opt-in."""
    if split == "golden":
        return load_items(data_dir / "golden" / "golden_20.jsonl")
    if split == "dev":
        path = data_dir / "dev.jsonl"
        return load_items(path) if path.is_file() else generate_dev()
    if split == "heldout":
        if not allow_heldout:
            raise PermissionError("heldout is only readable from the bench command")
        path = data_dir / "heldout.jsonl"
        return load_items(path) if path.is_file() else generate_heldout()
    path = data_dir / f"{split}.jsonl"
    if not path.is_file():
        raise FileNotFoundError(
            f"split '{split}' has no data yet ({path}); Phase 1 ships the golden set only"
        )
    return load_items(path)


__all__ = [
    "DATA_DIR",
    "DEV_COUNT",
    "DEV_SEED",
    "GOLDEN_COUNT",
    "GOLDEN_PATH",
    "GOLDEN_SEED",
    "HELDOUT_COUNT",
    "HELDOUT_SEED",
    "generate",
    "generate_dev",
    "generate_heldout",
    "load_golden",
    "load_items",
    "load_split",
    "write_golden",
]
