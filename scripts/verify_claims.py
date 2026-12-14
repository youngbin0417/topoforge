"""Check a report's claims mechanically (SPEC §8.4, AC-3.6).

Three rules, all text-level so they cannot be argued with:

1. every markdown table that carries a number must have ``provider_mode`` and ``n_items`` columns;
2. a row that is not ``real`` may not sit under a heading containing "요약" (the summary is where
   a reader takes a number as a result);
3. a prose line mentioning ``pass_rate`` must also name its ``provider_mode`` or carry a
   ``[real`` / ``[fixture`` / ``[simulated`` tag.

    uv run python scripts/verify_claims.py bench/*/report.md
    uv run python scripts/verify_claims.py            # defaults to bench/**

Exit code 0 when every report passes, 1 otherwise.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

NUMBER = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?![\w])")
METRIC_HEADER = re.compile(
    r"pass_rate|p95|cost|fitness|macro|severity|runbook|schema_violation|tokens|latency|score",
    re.IGNORECASE,
)
CLAIM = re.compile(r"pass_rate\D{0,4}[-+]?\d")
TAG = re.compile(r"\[(real|fixture|simulated|replay)\b", re.IGNORECASE)
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")


def _is_table_row(line: str) -> bool:
    return line.strip().startswith("|") and line.strip().endswith("|")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _has_number(cell: str) -> bool:
    return bool(NUMBER.search(cell.replace("`", "")))


def check(path: Path) -> list[str]:
    """Return one message per violation (empty means the report passes)."""
    problems: list[str] = []
    section = ""
    lines = path.read_text(encoding="utf-8").splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        heading = HEADING.match(line)
        if heading:
            section = heading.group(2)
            index += 1
            continue
        if (
            _is_table_row(line)
            and index + 1 < len(lines)
            and set(lines[index + 1].replace("|", "").strip()) <= set("-: ")
        ):
            header = [cell.lower() for cell in _cells(line)]
            index += 1  # separator
            body: list[list[str]] = []
            index += 1
            while index < len(lines) and _is_table_row(lines[index]):
                body.append(_cells(lines[index]))
                index += 1
            numeric = any(_has_number(cell) for row in body for cell in row)
            metric_table = any(METRIC_HEADER.search(cell) for cell in header)
            if numeric and metric_table and not {"provider_mode", "n_items"} <= set(header):
                problems.append(
                    f"{section or '(머리말)'}: 숫자 표에 provider_mode/n_items 열이 없다"
                )
            if "provider_mode" in header:
                column = header.index("provider_mode")
                for row in body:
                    if column >= len(row):
                        continue
                    mode = row[column].strip("` ")
                    if mode and mode != "real" and "요약" in section:
                        problems.append(f"§{section}: provider_mode={mode} 수치가 요약에 올라 있다")
            continue
        if (
            CLAIM.search(line)
            and not TAG.search(line)
            and "provider_mode" not in line
            and "SLA" not in line
        ):
            problems.append(f"{line.strip()[:80]}: pass_rate에 provider_mode 태그가 없다")
        index += 1
    return problems


def _default_targets() -> list[Path]:
    root = Path("bench")
    return sorted(root.rglob("report.md")) if root.is_dir() else []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="*", type=Path)
    args = parser.parse_args(argv)
    targets = args.reports or _default_targets()
    if not targets:
        print("검사할 리포트가 없다 (bench/*/report.md 또는 인자로 경로를 준다)")
        return 1
    failures = 0
    for path in targets:
        problems = check(path)
        if problems:
            failures += len(problems)
            print(f"FAIL {path}")
            for problem in problems:
                print(f"  - {problem}")
        else:
            print(f"OK   {path}")
    if failures:
        print(f"FAIL: {failures} claim(s) without a provider_mode tag")
        return 1
    print(f"OK: {len(targets)} report(s) checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
