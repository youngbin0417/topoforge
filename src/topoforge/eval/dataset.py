"""Dataset loading and the item → request adapter (SPEC §5.7, §8.0).

The loader refuses ``heldout`` for exploration — that split belongs to ``bench`` only, which
passes ``allow_heldout=True`` and is the one place allowed to read it. The adapter turns a
benchmark item into the payload the graph's entry node expects, so an evaluation measures the
workflow and not a hand-written glue layer.

Track dispatch lives here rather than in each track: a caller asks for ``track="b"`` and gets
that track's loader, renderer and item binding without knowing which module owns them.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..benchmarks.common.protocol import Item
from ..benchmarks.track_a import dataset as track_a
from ..benchmarks.track_b import dataset as track_b
from ..ir import Graph, TopoType

TRACKS: tuple[str, ...] = ("a", "b")


def _require_track(track: str) -> str:
    if track not in TRACKS:
        raise NotImplementedError(f"unknown track '{track}' (have {list(TRACKS)})")
    return track


def load_dataset(
    split: str = "dev",
    *,
    track: str = "a",
    path: str | Path | None = None,
    allow_heldout: bool = False,
) -> tuple[Item, ...]:
    """Load a split for exploration; ``heldout`` needs ``allow_heldout`` (bench only)."""
    _require_track(track)
    if split == "heldout" and not allow_heldout:
        raise PermissionError("heldout is only readable from the bench command (SPEC §8.0)")
    if track == "b":
        if path is not None:
            return tuple(track_b.load_items(Path(path)))
        return tuple(track_b.load_split(split, allow_heldout=allow_heldout))
    if path is not None:
        return tuple(track_a.load_items(Path(path)))
    return tuple(track_a.load_split(split, allow_heldout=allow_heldout))


def item_digest(item: Item) -> str:
    blob = json.dumps(
        {"id": item.item_id, "input": item.input, "gold": item.gold},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def dataset_sha256(items: tuple[Item, ...] | list[Item]) -> str:
    blob = "\n".join(item_digest(item) for item in items)
    return hashlib.sha256(blob.encode()).hexdigest()


def render_item_text(item: Item, *, track: str = "a") -> str:
    """The text a workflow reads, rendered by the track that owns the item."""
    if _require_track(track) == "b":
        return track_b.render_input(item)
    pages = item.input.get("pages")
    body = "\n\n".join(str(page) for page in pages) if isinstance(pages, list) else ""
    if not body:
        body = json.dumps(item.input, ensure_ascii=False, sort_keys=True)
    instruction = item.input.get("instruction")
    return f"{body}\n\n{instruction}" if isinstance(instruction, str) else body


def entry_inputs(graph: Graph) -> dict[str, TopoType]:
    entry = graph.nodes.get(graph.entry)
    return {} if entry is None else dict(entry.inputs)


def item_payload(graph: Graph, item: Item, *, track: str = "a") -> dict[str, Any]:
    """Bind one benchmark item to the entry node's input ports by name and type."""
    payload: dict[str, Any] = {}
    for port, topo in entry_inputs(graph).items():
        if port in item.input:
            payload[port] = item.input[port]
        elif topo.kind == "string":
            payload[port] = render_item_text(item, track=track)
        elif topo.kind in ("object", "map"):
            payload[port] = dict(item.input)
        else:
            payload[port] = item.input
    return payload


__all__ = [
    "TRACKS",
    "dataset_sha256",
    "entry_inputs",
    "item_digest",
    "item_payload",
    "load_dataset",
    "render_item_text",
]
