UV ?= uv

.PHONY: sync check lint typecheck test cov gate emit serve evolve status clean seeds-check \
	bench bench-compare verify-claims ablation docker-check quickstart sandbox-test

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

# Heldout measurement (the only reader of the heldout split). RUN=<run_id> benches that run's best
# genome; without RUN it benches every seed of the track.
TRACK ?= a
RUN ?=
bench:
ifdef RUN
	$(UV) run topoforge bench --track $(TRACK) --split heldout --run $(RUN)
else
	$(UV) run topoforge bench --track $(TRACK) --split heldout
endif

bench-compare:
	$(UV) run topoforge bench-compare $(A) $(B)

verify-claims:
	$(UV) run python scripts/verify_claims.py

ablation:
	$(UV) run python scripts/reflective_ablation.py

sandbox-test:
	$(UV) run pytest -q -m sandbox

# AC-3.4: build the emitted image and prove its healthcheck and /v1/run answer.
docker-check:
	$(UV) run topoforge emit seeds/track_a/seed_verified.json --out build/track_a --no-gate
	cd build/track_a/service && docker build -t topoforge-service:check .
	docker run --rm -d --name topoforge-check -p 18080:8000 topoforge-service:check
	@for i in $$(seq 1 30); do \
		if curl -fsS localhost:18080/healthz >/dev/null; then break; fi; sleep 1; \
	done
	curl -fsS localhost:18080/healthz
	curl -fsS -X POST localhost:18080/v1/run -H 'content-type: application/json' \
		-d '{"input": {"context": "Invoice 2026-001 for 1,250,000 KRW"}}' | head -c 400
	docker stop topoforge-check

# AC-3.8: everything a reader of the README needs, from a clean clone, without a key or a network.
quickstart:
	$(UV) sync
	$(UV) run topoforge validate seeds/track_a/seed_verified.json
	$(UV) run topoforge emit seeds/track_a/seed_verified.json --out build/track_a --no-gate
	$(UV) run pytest -q tests/unit tests/integration
	$(UV) run topoforge bench --track b --split golden --seed seed:search

seeds-check:
	$(UV) run pytest tests/unit/test_seeds.py -q

status:
	@echo "Phase 3 — reflective mutation, Track B, bench: make bench / make bench-compare / make ablation"
	@echo "Evidence: docs/phase3-verification.md"
	@echo "Reproduce everything with: make check && make gate && make evolve"

clean:
	rm -rf build runs bench .pytest_cache .ruff_cache .mypy_cache
