"""``topoforge.toml`` loading: defaults, overrides and the CLI-facing helpers (SPEC §9.1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from topoforge.config import RunConfig


def test_defaults_are_fixture_and_small() -> None:
    config = RunConfig()
    assert config.run.provider_mode == "fixture"
    assert config.run.track == "a"
    assert config.run.generations == 20
    assert config.run.population == 16
    assert config.run.offspring == 32
    assert config.asha.rungs == (0.1, 0.3, 1.0)
    assert config.archive.cost_bins == 8
    assert config.sla.min_pass_rate == 0.95


def test_toml_file_overrides_the_defaults(tmp_path: Path) -> None:
    path = tmp_path / "topoforge.toml"
    path.write_text(
        "\n".join(
            [
                "[run]",
                'track = "a"',
                "seed = 11",
                "generations = 3",
                'provider_mode = "fixture"',
                "",
                "[sla]",
                "min_pass_rate = 0.9",
                "max_cost_usd_per_run = 0.02",
                "",
                "[mutation]",
                "structural = 4",
                "crossover = 1",
                "",
                "[emit]",
                'objective = "cost"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    config = RunConfig.load(path)
    assert config.run.seed == 11
    assert config.run.generations == 3
    assert config.sla.min_pass_rate == 0.9
    assert config.sla.max_cost_usd_per_run == 0.02
    assert config.mutation.structural == 4
    assert config.emit.objective == "cost"


def test_with_run_only_touches_the_run_section() -> None:
    config = RunConfig().with_run(seed=42, generations=1)
    assert config.run.seed == 42
    assert config.run.generations == 1
    assert config.run.population == RunConfig().run.population
    assert config.asha == RunConfig().asha


def test_unknown_keys_are_rejected() -> None:
    with pytest.raises(ValueError):
        RunConfig.model_validate({"run": {"track": "a", "nonsense": 1}})


def test_a_bad_provider_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        RunConfig.model_validate({"run": {"provider_mode": "magic"}})


def test_document_round_trips_through_json() -> None:
    document = RunConfig().as_toml_document()
    assert document["run"]["track"] == "a"
    assert RunConfig.model_validate(document) == RunConfig()
