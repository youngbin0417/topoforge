UV ?= uv

.PHONY: sync check lint typecheck test cov gate emit serve clean status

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

status:
	@echo "Phase 1 — see docs/phase1-runtime-emitter-verification.md for the evidence table."
	@echo "Reproduce everything with: make check && make gate"

clean:
	rm -rf build runs .pytest_cache .ruff_cache .mypy_cache
