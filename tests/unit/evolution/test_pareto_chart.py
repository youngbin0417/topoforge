"""The Pareto chart is an artifact: it must parse as XML and say what each point is."""

from __future__ import annotations

import xml.etree.ElementTree as ElementTree
from collections.abc import Sequence
from pathlib import Path

from topoforge.evolution.pareto_chart import ChartPanel, ChartPoint, render_pareto_chart


def _point(
    kind: str, x: float, y: float, *, label: str = "", rank: int | None = None
) -> ChartPoint:
    return ChartPoint(
        kind=kind,  # type: ignore[arg-type]  # reason: the test drives every kind by name
        label=label,
        genome_id=f"g_{kind}",
        x=x,
        y=y,
        provider_mode="fixture",
        n_items=120,
        evidence="[T0]",
        rank=rank,
    )


def _panel(points: Sequence[ChartPoint], *, sla: float | None = 0.8) -> ChartPanel:
    return ChartPanel(
        title="Track A",
        subtitle="run `r` · provider_mode=fixture",
        points=tuple(points),
        sla_min_pass_rate=sla,
    )


def _classes(svg: str) -> list[str]:
    """Classes of the marks that belong to a candidate, not to the legend."""
    root = ElementTree.fromstring(svg)
    marks: list[str] = []
    for group in root.iter():
        if group.get("class") == "candidate":
            marks.extend(child.get("class", "") for child in group.iter())
    return marks


def test_chart_renders_a_well_formed_svg_with_two_panels() -> None:
    svg = render_pareto_chart(
        [
            _panel([_point("front", 0.001, 0.8, label="R1", rank=1)]),
            _panel([_point("baseline", 0.0, 0.0), _point("dominated", 0.002, 0.5)]),
        ],
        title="TopoForge bench-compare",
    )
    root = ElementTree.fromstring(svg)
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert root.get("role") == "img"
    assert root.get("viewBox") == "0 0 880 416"
    assert svg.count("<title>") == 3
    assert "Track A" in svg


def test_chart_marks_each_kind_separately() -> None:
    svg = render_pareto_chart(
        [
            _panel(
                [
                    _point("front", 0.001, 0.8, label="R1", rank=1),
                    _point("front", 0.002, 0.9, label="R2", rank=2),
                    _point("baseline", 0.0, 0.0),
                    _point("best", 0.002, 0.9),
                    _point("dominated", 0.003, 0.4),
                ]
            )
        ],
        title="chart",
    )
    classes = _classes(svg)
    assert classes.count("pt pt-front") == 2
    assert classes.count("pt pt-baseline") == 1
    assert classes.count("pt pt-best") == 1
    assert classes.count("pt pt-dominated") == 1
    assert svg.count('class="front-line"') == 1


def test_chart_draws_no_frontier_line_for_a_single_front_point() -> None:
    svg = render_pareto_chart(
        [_panel([_point("front", 0.001, 0.8, label="R1", rank=1)])], title="c"
    )
    assert "front-line" not in svg


def test_chart_escapes_labels_that_look_like_markup() -> None:
    svg = render_pareto_chart(
        [
            _panel(
                [
                    ChartPoint(
                        kind="baseline",
                        label='<script>&"x"',
                        genome_id="g_1",
                        x=0.0,
                        y=0.0,
                        provider_mode="fixture",
                        n_items=10,
                        evidence="[T0]",
                    )
                ]
            )
        ],
        title="a & b <c>",
    )
    root = ElementTree.fromstring(svg)
    texts = [element.text or "" for element in root.iter() if element.tag.endswith("text")]
    assert '<script>&"x"' in texts
    assert any("a & b <c>" in text for text in texts)


def test_chart_survives_zero_cost_and_a_single_point() -> None:
    svg = render_pareto_chart(
        [
            _panel(
                [
                    ChartPoint(
                        kind="baseline",
                        label="baseline",
                        genome_id="g_1",
                        x=0.0,
                        y=0.0,
                        provider_mode="fixture",
                        n_items=120,
                        evidence="[T0]",
                    )
                ]
            )
        ],
        title="c",
    )
    root = ElementTree.fromstring(svg)
    assert "$0" in [element.text for element in root.iter() if element.tag.endswith("text")]


def test_chart_latency_axis_relabels_the_x_axis() -> None:
    svg = render_pareto_chart(
        [_panel([_point("front", 250.0, 0.8, label="R1", rank=1)])], title="c", x_axis="latency"
    )
    assert "p95 지연 (ms)" in svg


def test_every_tooltip_names_its_candidate() -> None:
    svg = render_pareto_chart(
        [
            _panel(
                [
                    _point("baseline", 0.0, 0.0),
                    _point("front", 0.001, 0.8, label="R1", rank=1),
                    _point("dominated", 0.003, 0.4),
                ]
            )
        ],
        title="c",
    )
    root = ElementTree.fromstring(svg)
    first_lines = [
        (element.text or "").splitlines()[0]
        for element in root.iter()
        if element.tag.endswith("title")
    ]
    assert all(not line.startswith(" ·") for line in first_lines)
    assert "지배된 후보 · g_dominated" in first_lines


def test_chart_tooltip_carries_the_conditions_of_the_point() -> None:
    svg = render_pareto_chart(
        [_panel([_point("front", 0.0016, 0.625, label="R1", rank=1)])], title="c"
    )
    assert "provider_mode=fixture" in svg
    assert "n_items=120" in svg
    assert "[T0]" in svg
    assert "$0.0016" in svg


def test_chart_writes_a_file_that_parses(tmp_path: Path) -> None:
    path = tmp_path / "pareto.svg"
    path.write_text(
        render_pareto_chart([_panel([_point("front", 0.001, 0.8, label="R1", rank=1)])], title="c"),
        encoding="utf-8",
    )
    assert ElementTree.parse(path).getroot().tag.endswith("svg")


def test_chart_keeps_every_coordinate_inside_the_canvas() -> None:
    svg = render_pareto_chart(
        [
            _panel(
                [
                    _point("baseline", 0.0, 0.0),
                    _point("front", 0.5, 1.0, label="R1", rank=1),
                    _point("front", 1.0, 0.0, label="R2", rank=2),
                    _point("dominated", 1.0, 1.0),
                ]
            ),
            _panel([_point("baseline", 0.0, 0.5)]),
        ],
        title="chart",
    )
    root = ElementTree.fromstring(svg)
    width, height = float(root.get("width")), float(root.get("height"))
    for element in root.iter():
        for attribute in ("x", "y", "cx", "cy", "x1", "y1", "x2", "y2"):
            value = element.get(attribute)
            if value is None:
                continue
            limit = width if attribute.startswith("x") else height
            assert -0.01 <= float(value) <= limit + 0.01


def test_two_front_points_at_the_same_cost_draw_a_vertical_step() -> None:
    svg = render_pareto_chart(
        [
            _panel(
                [
                    _point("front", 0.001, 0.8, label="R1", rank=1),
                    _point("front", 0.001, 0.0, label="R2", rank=2),
                ]
            )
        ],
        title="chart",
    )
    root = ElementTree.fromstring(svg)
    paths = [element.get("d") for element in root.iter() if element.get("class") == "front-line"]
    assert len(paths) == 1
    assert paths[0] is not None and "V" in paths[0]
