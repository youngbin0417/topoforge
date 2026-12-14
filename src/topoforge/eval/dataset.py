"""Dataset loading and the item → request adapter (SPEC §5.7, §8.0).

The loader refuses ``heldout`` — that split belongs to ``bench`` only. The adapter turns a
benchmark item into the payload the graph's entry node expects, so an evaluation measures the
workflow and not a hand-written glue layer.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ..benchmarks.common.protocol import Item
from ..benchmarks.track_a import dataset as track_a
from ..ir import Graph, TopoType


def load_dataset(
    split: str = "dev", *, track: str = "a", path: str | Path | None = None
) -> tuple[Item, ...]:
    """Load a split for exploration. ``heldout`` is refused outside ``bench``."""
    if split == "heldout":
        raise PermissionError("heldout is only readable from the bench command (SPEC §8.0)")
    if track != "a":
        raise NotImplementedError(f"Phase 2 ships track 'a' only (asked for '{track}')")
    if path is not None:
        return tuple(track_a.load_items(Path(path)))
    return tuple(track_a.load_split(split))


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


def render_item_text(item: Item) -> str:
    """The document a Track A workflow reads: pages joined, instruction last."""
    pages = item.input.get("pages")
    body = "\n\n".join(str(page) for page in pages) if isinstance(pages, list) else ""
    if not body:
        body = json.dumps(item.input, ensure_ascii=False, sort_keys=True)
    instruction = item.input.get("instruction")
    return f"{body}\n\n{instruction}" if isinstance(instruction, str) else body


def entry_inputs(graph: Graph) -> dict[str, TopoType]:
    entry = graph.nodes.get(graph.entry)
    return {} if entry is None else dict(entry.inputs)


def item_payload(graph: Graph, item: Item) -> dict[str, Any]:
    """Bind one benchmark item to the entry node's input ports by name and type."""
    payload: dict[str, Any] = {}
    for port, topo in entry_inputs(graph).items():
        if port in item.input:
            payload[port] = item.input[port]
        elif topo.kind == "string":
            payload[port] = render_item_text(item)
        elif topo.kind in ("object", "map"):
            payload[port] = dict(item.input)
        else:
            payload[port] = item.input
    return payload


__all__ = [
    "dataset_sha256",
    "entry_inputs",
    "item_digest",
    "item_payload",
    "load_dataset",
    "render_item_text",
]
