"""Evaluation result cache (SPEC §5.7).

Key: ``(genome_hash, item_hash, provider_mode, seed, repetition)``. A hit costs zero, which is
what makes ASHA's paired re-evaluation of the same subset cheap. The cache is in-memory by
default and can persist to JSONL so a resumed run does not pay twice.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .results import ItemResult


class EvalCache:
    def __init__(self, *, seed: int = 0, path: Path | None = None) -> None:
        self.seed = seed
        self.path = path
        self.hits = 0
        self.misses = 0
        self._store: dict[str, ItemResult] = {}
        if path is not None and path.is_file():
            self._load(path)

    def key(self, *, genome_id: str, item_id: str, provider_mode: str, repetition: int = 0) -> str:
        raw = f"{genome_id}|{item_id}|{provider_mode}|{self.seed}|{repetition}"
        return hashlib.sha256(raw.encode()).hexdigest()[:32]

    def get(self, key: str) -> ItemResult | None:
        found = self._store.get(key)
        if found is None:
            self.misses += 1
        else:
            self.hits += 1
        return found

    def put(self, key: str, result: ItemResult) -> None:
        self._store[key] = result

    def __len__(self) -> int:
        return len(self._store)

    def _load(self, path: Path) -> None:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload = json.loads(line)
            self._store[str(payload["key"])] = ItemResult.from_dict(payload["result"])

    def flush(self) -> None:
        """Write the cache to ``path`` (no-op without one). Never called by tests."""
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"key": key, "result": result.as_dict()}, ensure_ascii=False, sort_keys=True)
            for key, result in sorted(self._store.items())
        ]
        self.path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


__all__ = ["EvalCache"]
