"""SPEC §8.3 structure comparison, shared by the bench and bench-compare reports.

``structure_profile`` reads a graph; ``compare_structure`` returns the rows and the explanations
AC-3.7 asks for. They live here rather than in ``bench.py`` because both reports use them and
``compare_report`` must not import the bench report module (which imports it back).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..ir import Graph, LLMNode


def structure_profile(graph: Graph) -> dict[str, Any]:
    """Node count, parallel width and tiers — the three axes §8.3 compares."""
    kinds: dict[str, int] = {}
    for node in graph.nodes.values():
        kinds[node.kind] = kinds.get(node.kind, 0) + 1
    depth = {node_id: 1 for node_id in graph.nodes}
    changed = True
    while changed:
        changed = False
        for edge in graph.edges:
            if depth[edge.src.node] + 1 > depth.get(edge.dst.node, 0):
                depth[edge.dst.node] = depth[edge.src.node] + 1
                changed = True
    tiers = sorted({node.tier for node in graph.nodes.values() if isinstance(node, LLMNode)})
    fanout_width = max(
        (node.branches for node in graph.nodes.values() if node.kind == "fanout"), default=1
    )
    return {
        "node_count": len(graph.nodes),
        "kinds": dict(sorted(kinds.items())),
        "depth": max(depth.values()) if depth else 0,
        "llm_count": kinds.get("llm", 0),
        "llm_tiers": tiers,
        "fanout_width": fanout_width,
        "has_router": kinds.get("router", 0) > 0,
        "has_tool": kinds.get("tool", 0) > 0,
        "has_verifier": kinds.get("verifier", 0) > 0,
        "max_loop_iterations": graph.max_loop_iterations,
    }


def expectation(track: str) -> dict[str, Any]:
    """SPEC §8.3's expected shape per track."""
    if track == "b":
        return {
            "shape": "flat",
            "max_node_count": 6,
            "max_depth": 4,
            "llm_count": 1,
            "llm_tiers": ["small", "nano"],
            "wants_router": True,
            "wants_tool": True,
            "wants_verifier": True,
            "parallel_allowed": False,
        }
    return {
        "shape": "deep",
        "min_node_count": 2,
        "min_depth": 2,
        "llm_count": 1,
        "llm_tiers": ["medium", "large"],
        "wants_router": False,
        "wants_tool": False,
        "wants_verifier": True,
        "parallel_allowed": True,
    }


def compare_structure(
    profile: Mapping[str, Any], track: str
) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """Rows of ``(항목, 실제, 일치)`` plus one explanation per mismatch (AC-3.7)."""
    want = expectation(track)
    rows: list[tuple[str, str, bool]] = []
    notes: list[str] = []

    if track == "b":
        flat = (
            profile["depth"] <= want["max_depth"]
            and profile["node_count"] <= want["max_node_count"]
        )
        rows.append(
            ("구조(flat)", f"depth {profile['depth']}, nodes {profile['node_count']}", flat)
        )
        if not flat:
            notes.append(
                "Track B의 3초 예산은 깊은 사슬을 허용하지 않는다. depth가 예상보다 큰 이유는 "
                "분기 병합이나 repair 노드가 붙었기 때문이며, p95가 SLA 안이면 구조만으로 "
                "탈락은 아니다."
            )
    else:
        deep = (
            profile["depth"] >= want["min_depth"]
            and profile["node_count"] >= want["min_node_count"]
        )
        rows.append(
            ("구조(deep)", f"depth {profile['depth']}, nodes {profile['node_count']}", deep)
        )
        if not deep:
            notes.append(
                "Track A는 근거 검증이 필요해 검증 노드가 있는 깊은 구조를 기대한다. 한 노드짜리 "
                "구조는 schema_violation_rate가 낮을 때만 정당화된다."
            )

    rows.append(
        (
            "LLM 수",
            str(profile["llm_count"]),
            profile["llm_count"] == want["llm_count"],
        )
    )
    if profile["llm_count"] != want["llm_count"]:
        notes.append(
            f"LLM 노드가 {profile['llm_count']}개다. 예상은 {want['llm_count']}개였고, 차이는 "
            "분해(S-7)나 병렬화(S-2) 또는 fanout 복제 때문이다."
        )
    tiers_ok = (
        bool(set(profile["llm_tiers"]) & set(want["llm_tiers"])) if profile["llm_tiers"] else False
    )
    rows.append(("tier", ", ".join(profile["llm_tiers"]) or "-", tiers_ok))
    if not tiers_ok:
        notes.append(
            f"tier가 {profile['llm_tiers']}다. 예상은 {want['llm_tiers']}이며, SLA를 만족하는 한 "
            "더 싼 tier는 개선이지만 정확도 손실은 리포트 숫자로만 판단한다."
        )
    rows.append(
        (
            "router",
            "있음" if profile["has_router"] else "없음",
            profile["has_router"] == want["wants_router"],
        )
    )
    if profile["has_router"] != want["wants_router"]:
        notes.append(
            "router가 없다. Track B는 입력을 결정적으로 나눠야 3초/비용 예산을 지킬 수 있어 "
            "S-5 또는 seed:router가 후보이며, 없는 구조는 모든 항목에 같은 비용을 쓴다."
            if track == "b"
            else "router가 있다. Track A의 예상 구조에는 없지만, 긴 문서만 비싼 모델로 보내는 "
            "분기는 근거 검증을 해치지 않는다."
        )
    rows.append(
        (
            "검색 툴",
            "있음" if profile["has_tool"] else "없음",
            profile["has_tool"] == want["wants_tool"],
        )
    )
    if profile["has_tool"] != want["wants_tool"]:
        notes.append(
            "검색 툴이 없다. 러너북 top-1은 검색 없이 맞힐 수 없으므로 R-4가 후보가 된다."
            if track == "b"
            else "검색 툴이 있다. Track A의 예상 구조에는 없지만 인용 실패(context_insufficient)를 "
            "줄이는 방향이며, 비용은 리터럴 숫자로만 판단한다."
        )
    rows.append(
        (
            "검증 노드",
            "있음" if profile["has_verifier"] else "없음",
            profile["has_verifier"] == want["wants_verifier"],
        )
    )
    if profile["has_verifier"] != want["wants_verifier"]:
        notes.append(
            "검증 노드가 없다. 스키마 위반이 그대로 출력으로 나가므로 S-1/R-3가 후보가 된다."
        )
    parallel = profile["fanout_width"] > 1
    if track == "b" and parallel:
        notes.append(
            "Track B에 fanout이 있다. 3초 예산에서 병렬 fanout은 위험한 변이(§8.3)이며, p95가 "
            "SLA를 넘으면 emit 대상에서 빠진다."
        )
    if track == "a" and not parallel:
        notes.append(
            "Track A에 fanout이 없다(허용 범위). 정확도 상한을 올리려면 S-2가 후보가 된다."
        )
    return rows, notes


__all__ = ["compare_structure", "expectation", "structure_profile"]
