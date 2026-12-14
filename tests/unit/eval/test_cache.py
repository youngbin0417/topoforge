"""The result cache: a hit costs nothing, a different condition is a different key (SPEC §5.7)."""

from __future__ import annotations

from pathlib import Path

from topoforge.eval.cache import EvalCache
from topoforge.eval.results import ItemResult


def _result(item_id: str = "a_dev_001", *, passed: bool = True) -> ItemResult:
    return ItemResult(
        item_id=item_id,
        passed=passed,
        score=1.0,
        latency_ms=1.5,
        planner_overhead_ms=0.5,
        cost_usd=0.001,
        tokens_in=100,
        tokens_out=10,
        schema_violation=False,
        status="ok",
        failure_class="unclassified",
    )


def test_a_miss_then_a_hit() -> None:
    cache = EvalCache(seed=7)
    key = cache.key(genome_id="g_1", item_id="a_dev_001", provider_mode="fixture")
    assert cache.get(key) is None
    cache.put(key, _result())
    assert cache.get(key) == _result()
    assert (cache.hits, cache.misses) == (1, 1)
    assert len(cache) == 1


def test_every_condition_changes_the_key() -> None:
    cache = EvalCache(seed=7)
    base = cache.key(genome_id="g_1", item_id="a_dev_001", provider_mode="fixture")
    assert cache.key(genome_id="g_2", item_id="a_dev_001", provider_mode="fixture") != base
    assert cache.key(genome_id="g_1", item_id="a_dev_002", provider_mode="fixture") != base
    assert cache.key(genome_id="g_1", item_id="a_dev_001", provider_mode="real") != base
    assert (
        cache.key(genome_id="g_1", item_id="a_dev_001", provider_mode="fixture", repetition=1)
        != base
    )


def test_seed_is_part_of_the_key() -> None:
    first = EvalCache(seed=1).key(genome_id="g_1", item_id="i", provider_mode="fixture")
    second = EvalCache(seed=2).key(genome_id="g_1", item_id="i", provider_mode="fixture")
    assert first != second


def test_persistence_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "cache.jsonl"
    cache = EvalCache(seed=7, path=path)
    key = cache.key(genome_id="g_1", item_id="a_dev_001", provider_mode="fixture")
    cache.put(key, _result())
    cache.flush()

    reloaded = EvalCache(seed=7, path=path)
    assert reloaded.get(key) == _result()
    assert len(reloaded) == 1
