"""Fail if the engine or an emitted tree imports an agent framework (AGENTS N-4).

Scans every ``.py`` file under the given roots (default: ``src`` and any emitted trees passed
on the command line) for imports of langgraph, langchain, autogen, crewai or dspy.
Exit code 0 means clean; 1 means at least one offending import.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

BANNED = {"langgraph", "langchain", "autogen", "crewai", "dspy"}


def offenders(root: Path) -> list[tuple[Path, str]]:
    hits: list[tuple[Path, str]] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if name.split(".")[0] in BANNED:
                    hits.append((path, name))
    return hits


def main(argv: list[str]) -> int:
    roots = [Path(arg) for arg in argv[1:]] or [Path("src")]
    failures = 0
    for root in roots:
        if not root.exists():
            print(f"skip missing root: {root}")
            continue
        for path, name in offenders(root):
            print(f"{path}: imports '{name}'")
            failures += 1
    if failures:
        print(f"FAIL: {failures} framework import(s) found")
        return 1
    print("OK: no graph-framework imports")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
