"""IR purity guard (AGENTS N-5): `ir/` imports stdlib + pydantic only, no I/O.

This is the local, import-linter-free version of the contract. It scans source text so a
forbidden import fails the unit suite even before CI's import-linter runs.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

IR_DIR = Path(__file__).resolve().parents[3] / "src" / "topoforge" / "ir"
# N-5 is "stdlib + pydantic"; stdlib_module_names is the machine-checkable form of that.
ALLOWED_ROOTS = set(sys.stdlib_module_names) | {"pydantic"}


def _ir_files() -> list[Path]:
    files = sorted(IR_DIR.glob("*.py"))
    assert files, f"no IR modules found under {IR_DIR}"
    return files


def test_ir_modules_import_only_stdlib_and_pydantic() -> None:
    offenders: dict[str, set[str]] = {}
    for path in _ir_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        roots: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.add(node.module.split(".")[0])
        illegal = roots - ALLOWED_ROOTS
        if illegal:
            offenders[path.name] = illegal
    assert offenders == {}, f"ir/ must not import beyond {sorted(ALLOWED_ROOTS)}: {offenders}"


def test_ir_modules_do_not_touch_environment_or_files() -> None:
    forbidden_calls = {"open", "input", "eval", "exec", "__import__"}
    hits: dict[str, set[str]] = {}
    for path in _ir_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {
            node.func.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        illegal = names & forbidden_calls
        if illegal:
            hits[path.name] = illegal
    assert hits == {}, f"ir/ must stay pure: {hits}"


def test_ir_public_api_is_exported() -> None:
    import topoforge.ir as ir

    missing = [name for name in ir.__all__ if not hasattr(ir, name)]
    assert missing == [], f"__all__ names missing from the module: {missing}"
    for name in ("TopoType", "Graph", "TopologyGenome", "validate_graph"):
        assert name in ir.__all__
