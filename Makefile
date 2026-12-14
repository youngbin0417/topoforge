UV ?= uv

.PHONY: sync check lint typecheck test cov gate emit serve evolve status clean seeds-check

sync:
	$(UV) sync

lint:
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run python scripts/check_no_graph_frameworks.py src
	$(UV) run lint-imports

typecheck:
	$(UV) run mypy --strict src

test:
	$(UV) run pytest

check: lint typecheck test

cov:
	$(UV) run pytest --cov=topoforge.ir --cov-report=term

gate:
	$(UV) run topoforge emit seeds/track_a/seed_verified.json --out build/track_a

emit:
	$(UV) run topoforge emit seeds/track_a/seed_verified.json --out build/track_a --no-gate

serve:
	$(UV) run topoforge serve --service build/track_a/service

evolve:
	$(UV) run topoforge evolve --generations 5 --out runs

seeds-check:
	$(UV) run pytest tests/unit/test_seeds.py -q

status:
	@echo "Phase 2 — evolve: make evolve / topoforge evolve -c topoforge.toml"
	@echo "Evidence: docs/phase2-evolution-verification.md"
	@echo "Reproduce everything with: make check && make gate && make evolve"

clean:
	rm -rf build runs .pytest_cache .ruff_cache .mypy_cache
