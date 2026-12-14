"""Pure-stdlib Pareto chart for the bench-compare report (AC-3.7).

The chart is a string of SVG built from ``xml.sax.saxutils`` — no matplotlib, no jinja2, no
network. That keeps ``bench-compare`` inside the base install and makes the output something a
GitHub README renders: a transparent background, colours that survive both light and dark themes,
a ``prefers-color-scheme`` correction where the renderer honours it, and text labels next to the
points so the chart still reads when a renderer drops ``<title>`` tooltips.

Every point is described by its own ``provider_mode`` and ``n_items`` (AGENTS §6.1): a chart is
evidence too, so a point never travels without its conditions.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal
from xml.sax.saxutils import escape

PointKind = Literal["baseline", "front", "dominated", "best"]
Axis = Literal["cost", "latency"]

_PANEL_PITCH = 428
_LEFT = 24
_PLOT_OFFSET = 50
_PLOT_WIDTH = 340
_PLOT_TOP = 116
_PLOT_HEIGHT = 236
_HEIGHT = 416
_LEGEND_SLOT = 150

_COLOURS = {
    "text": "#57606a",
    "grid": "#8c959f",
    "front": "#0969da",
    "baseline": "#bc4c00",
    "dominated": "#8c959f",
    "best": "#1a7f37",
    "sla": "#cf222e",
}

_LABELS: dict[PointKind, str] = {
    "front": "파레토 프론티어",
    "baseline": "베이스라인",
    "best": "방출 대상",
    "dominated": "지배된 후보",
}
_LEGEND_ORDER: tuple[PointKind, ...] = ("front", "baseline", "best", "dominated")


@dataclass(frozen=True)
class ChartPoint:
    """One candidate on the chart: a measured row, never a bare number."""

    kind: PointKind
    label: str
    genome_id: str
    x: float
    y: float
    provider_mode: str
    n_items: int
    evidence: str
    rank: int | None = None
    detail: str = ""


@dataclass(frozen=True)
class ChartPanel:
    """One track: its own candidates, SLA line and title."""

    title: str
    subtitle: str
    points: tuple[ChartPoint, ...]
    sla_min_pass_rate: float | None = None


def _num(value: float) -> str:
    """Coordinate text with two decimals and never ``-0.00``."""
    return f"{round(value, 2) + 0.0:.2f}"


def _money(value: float) -> str:
    if value == 0:
        return "$0"
    return "$" + f"{value:.5f}".rstrip("0").rstrip(".")


def _millis(value: float) -> str:
    return f"{value:.0f}" if value >= 10 else f"{value:.1f}"


def _x_ticks(high: float, axis: Axis) -> list[tuple[float, str]]:
    format_value = _money if axis == "cost" else _millis
    if high <= 0:
        return [(0.0, format_value(0.0))]
    return [
        (high * fraction, format_value(high * fraction)) for fraction in (0.0, 0.25, 0.5, 0.75, 1.0)
    ]


def _escape(text: str) -> str:
    return escape(text, {'"': "&quot;"})


def _style() -> str:
    """Base colours are attributes; this block only corrects them on a dark background."""
    return (
        "<style>"
        "@media (prefers-color-scheme: dark){"
        ".lbl{fill:#c9d1d9}"
        ".axis{stroke:#6e7681}"
        ".title{fill:#e6edf3}"
        "}"
        "</style>"
    )


def _point_mark(point: ChartPoint, cx: float, cy: float) -> str:
    if point.kind == "baseline":
        return (
            f'<rect class="pt pt-baseline" x="{_num(cx - 5)}" y="{_num(cy - 5)}" width="10" '
            f'height="10" fill="{_COLOURS["baseline"]}" stroke="none"/>'
        )
    if point.kind == "best":
        return (
            f'<polygon class="pt pt-best" points="{_num(cx)},{_num(cy - 8)} {_num(cx + 8)},'
            f'{_num(cy)} {_num(cx)},{_num(cy + 8)} {_num(cx - 8)},{_num(cy)}" '
            f'fill="{_COLOURS["best"]}" stroke="#ffffff" stroke-width="1"/>'
        )
    if point.kind == "dominated":
        return (
            f'<circle class="pt pt-dominated" cx="{_num(cx)}" cy="{_num(cy)}" r="3.5" '
            f'fill="none" stroke="{_COLOURS["dominated"]}" stroke-width="1.2" opacity="0.85"/>'
        )
    rank = (
        ""
        if point.rank is None
        else (
            f'<text x="{_num(cx)}" y="{_num(cy + 3)}" text-anchor="middle" font-size="8" '
            f'fill="#ffffff" font-weight="600">{point.rank}</text>'
        )
    )
    return (
        f'<circle class="pt pt-front" cx="{_num(cx)}" cy="{_num(cy)}" r="7" '
        f'fill="{_COLOURS["front"]}" stroke="none"/>' + rank
    )


def _tooltip(point: ChartPoint, axis: Axis) -> str:
    x_text = f"cost/run {_money(point.x)}" if axis == "cost" else f"p95 {_millis(point.x)} ms"
    name = point.label or _LABELS.get(point.kind, point.genome_id)
    lines = [
        f"{name} · {point.genome_id}",
        f"pass_rate {point.y:.3f} · {x_text}",
        f"provider_mode={point.provider_mode} · n_items={point.n_items} · {point.evidence}",
    ]
    if point.detail:
        lines.append(point.detail)
    return "\n".join(lines)


def _front_path(
    points: Sequence[ChartPoint], to_x: Callable[[float], float], to_y: Callable[[float], float]
) -> str:
    """The staircase through the frontier: right along one candidate, up to the next."""
    ordered: list[ChartPoint] = []
    for point in sorted(points, key=lambda item: (item.x, -item.y)):
        same_x = ordered and math.isclose(ordered[-1].x, point.x, rel_tol=1e-9, abs_tol=1e-12)
        same_y = ordered and math.isclose(ordered[-1].y, point.y, rel_tol=1e-9, abs_tol=1e-12)
        if same_x and same_y:
            continue
        ordered.append(point)
    commands = [f"M {_num(to_x(ordered[0].x))},{_num(to_y(ordered[0].y))}"]
    for current, following in itertools.pairwise(ordered):
        commands.append(f"H {_num(to_x(following.x))} V {_num(to_y(following.y))}")
        commands.append(f"H {_num(to_x(current.x))} V {_num(to_y(current.y))}")
    return " ".join(commands)


def _legend_entry(kind: PointKind, cursor: float) -> str:
    mark = _point_mark(
        ChartPoint(
            kind=kind,
            label="",
            genome_id="",
            x=0.0,
            y=0.0,
            provider_mode="",
            n_items=0,
            evidence="",
        ),
        cursor + 6,
        54,
    )
    text = (
        f'<text x="{_num(cursor + 16)}" y="58" font-size="11" fill="{_COLOURS["text"]}" '
        f'class="lbl">{_escape(_LABELS[kind])}</text>'
    )
    return mark + text


def _legend(points: Sequence[ChartPoint], *, has_sla: bool) -> str:
    """One row of entries on a fixed pitch, so a longer Korean label cannot run into the next."""
    parts: list[str] = []
    slot = float(_LEFT)
    for kind in _LEGEND_ORDER:
        if not any(point.kind == kind for point in points):
            continue
        parts.append(_legend_entry(kind, slot))
        slot += _LEGEND_SLOT
    cursor = slot
    if has_sla:
        parts.append(
            f'<line x1="{_num(cursor)}" y1="54" x2="{_num(cursor + 18)}" y2="54" '
            f'stroke="{_COLOURS["sla"]}" stroke-width="1.5" stroke-dasharray="4 3"/>'
        )
        parts.append(
            f'<text x="{_num(cursor + 24)}" y="58" font-size="11" fill="{_COLOURS["text"]}" '
            'class="lbl">SLA 최소 pass_rate</text>'
        )
    return "".join(parts)


def _panel(panel: ChartPanel, index: int, axis: Axis, x_label: str) -> list[str]:
    origin = _LEFT + index * _PANEL_PITCH
    left = origin + _PLOT_OFFSET
    bottom = _PLOT_TOP + _PLOT_HEIGHT
    parts: list[str] = [
        f'<text x="{origin}" y="88" font-size="13" font-weight="600" fill="{_COLOURS["text"]}" '
        f'class="title panel-title">{_escape(panel.title)}</text>',
        f'<text x="{origin}" y="104" font-size="10.5" fill="{_COLOURS["text"]}" class="lbl">'
        f"{_escape(panel.subtitle)}</text>",
        f'<rect x="{_num(left)}" y="{_PLOT_TOP}" width="{_PLOT_WIDTH}" height="{_PLOT_HEIGHT}" '
        f'fill="none" stroke="{_COLOURS["grid"]}" stroke-width="1" class="axis"/>',
    ]
    for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
        grid_y = bottom - fraction * _PLOT_HEIGHT
        parts.append(
            f'<line x1="{_num(left)}" y1="{_num(grid_y)}" x2="{_num(left + _PLOT_WIDTH)}" '
            f'y2="{_num(grid_y)}" stroke="{_COLOURS["grid"]}" stroke-width="0.5" opacity="0.35"/>'
        )
        parts.append(
            f'<text x="{_num(left - 8)}" y="{_num(grid_y + 3.5)}" text-anchor="end" '
            f'font-size="9.5" fill="{_COLOURS["text"]}" class="lbl">{fraction:g}</text>'
        )
    if not panel.points:
        parts.append(
            f'<text x="{_num(left + _PLOT_WIDTH / 2)}" y="{_num(_PLOT_TOP + _PLOT_HEIGHT / 2)}" '
            f'text-anchor="middle" font-size="11" fill="{_COLOURS["text"]}" class="lbl">'
            "후보 없음</text>"
        )
    high = max((point.x for point in panel.points), default=0.0)
    high = high if math.isfinite(high) and high > 0 else 0.0

    def to_x(value: float) -> float:
        if high <= 0:
            return left + 2
        return left + min(1.0, max(0.0, value / high)) * _PLOT_WIDTH

    def to_y(value: float) -> float:
        return bottom - min(1.0, max(0.0, value)) * _PLOT_HEIGHT

    for value, label in _x_ticks(high, axis):
        parts.append(
            f'<text x="{_num(to_x(value))}" y="{_num(bottom + 16)}" text-anchor="middle" '
            f'font-size="9.5" fill="{_COLOURS["text"]}" class="lbl">{_escape(label)}</text>'
        )
    parts.append(
        f'<text x="{_num(left + _PLOT_WIDTH / 2)}" y="{_num(bottom + 34)}" text-anchor="middle" '
        f'font-size="10.5" fill="{_COLOURS["text"]}" class="lbl">{_escape(x_label)}</text>'
    )
    if panel.sla_min_pass_rate is not None:
        sla_y = to_y(panel.sla_min_pass_rate)
        parts.append(
            f'<line x1="{_num(left)}" y1="{_num(sla_y)}" x2="{_num(left + _PLOT_WIDTH)}" '
            f'y2="{_num(sla_y)}" stroke="{_COLOURS["sla"]}" stroke-width="1.2" '
            f'stroke-dasharray="5 4" opacity="0.85"/>'
        )
        parts.append(
            f'<text x="{_num(left + _PLOT_WIDTH - 4)}" y="{_num(sla_y - 5)}" text-anchor="end" '
            f'font-size="9" fill="{_COLOURS["sla"]}" class="lbl">SLA {panel.sla_min_pass_rate:g}'
            "</text>"
        )
    front = [point for point in panel.points if point.kind == "front"]
    if len(front) >= 2:
        parts.append(
            f'<path class="front-line" d="{_front_path(front, to_x, to_y)}" fill="none" '
            f'stroke="{_COLOURS["front"]}" stroke-width="2" opacity="0.55"/>'
        )
    placed: list[tuple[float, float]] = []
    for point in panel.points:
        cx = to_x(point.x)
        cy = to_y(point.y)
        parts.append(
            f'<g class="candidate"><title>{_escape(_tooltip(point, axis))}</title>'
            f"{_point_mark(point, cx, cy)}</g>"
        )
        if point.kind == "dominated" or not point.label:
            continue
        text_y = max(_PLOT_TOP + 8.0, cy - 10)
        for other_y, other_x in placed:
            if abs(other_y - text_y) < 12 and abs(other_x - cx) < 96:
                text_y = other_y - 12
        text_y = max(_PLOT_TOP + 8.0, text_y)
        placed.append((text_y, cx))
        anchor = "end" if cx > left + _PLOT_WIDTH * 0.78 else "start"
        text_x = cx - 10 if anchor == "end" else cx + 10
        parts.append(
            f'<text x="{_num(text_x)}" y="{_num(text_y)}" text-anchor="{anchor}" font-size="9.5" '
            f'fill="{_COLOURS["text"]}" class="lbl">{_escape(point.label)}</text>'
        )
    return parts


def render_pareto_chart(panels: Sequence[ChartPanel], *, title: str, x_axis: Axis = "cost") -> str:
    """Render one SVG figure with a panel per track (``x`` cost or p95, ``y`` pass_rate)."""
    width = _LEFT + _PANEL_PITCH * max(1, len(panels))
    x_label = "cost/run (USD)" if x_axis == "cost" else "p95 지연 (ms)"
    points = [point for panel in panels for point in panel.points]
    has_sla = any(panel.sla_min_pass_rate is not None for panel in panels)
    body: list[str] = [
        f'<text x="{_LEFT}" y="26" font-size="15" font-weight="600" fill="{_COLOURS["text"]}" '
        f'class="title">{_escape(title)}</text>',
        f'<text x="{_LEFT}" y="41" font-size="10.5" fill="{_COLOURS["text"]}" class="lbl">'
        f"x = {_escape(x_label)} · y = pass_rate (0-1)</text>",
        _legend(points, has_sla=has_sla),
    ]
    for index, panel in enumerate(panels):
        body.extend(_panel(panel, index, x_axis, x_label))
    desc = (
        f"{title} — x: {x_label}, y: pass_rate. "
        "각 후보의 조건은 툴팁에 provider_mode와 n_items로 표시된다."
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{_HEIGHT}" '
        f'viewBox="0 0 {width} {_HEIGHT}" role="img" aria-label="{_escape(title)}" '
        f'font-family="ui-sans-serif, -apple-system, Segoe UI, Noto Sans KR, sans-serif">'
        f"{_style()}<desc>{_escape(desc)}</desc>" + "".join(body) + "</svg>\n"
    )


__all__ = ["Axis", "ChartPanel", "ChartPoint", "PointKind", "render_pareto_chart"]
