UV ?= uv

.PHONY: sync check lint typecheck test cov gate emit serve evolve status clean seeds-check \
	bench bench-compare verify-claims ablation docker-context docker-build docker-check \
	docker-check-b docker-run docker-up quickstart sandbox-test

DOCKER ?= docker
COMPOSE ?= $(DOCKER) compose
IMAGE_A ?= topoforge-service:check
IMAGE_B ?= topoforge-service:check-b
DOCKER_PORT ?= 18080
PORT ?= 8000
PROVIDER_MODE ?= fixture
ENV_FILE ?= .env
TRACK_B_SEED ?= build/track_b/seed_search.json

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

# AC-3.4 needs a daemon; everything that decides what the image would carry does not. This target
# is the part that runs on a machine without Docker: emit both tracks, then check the build
# context, Dockerfile, compose file and env example against SPEC §7.4.
docker-context:
	$(UV) run topoforge emit seeds/track_a/seed_verified.json --out build/track_a --no-gate
	$(UV) run python scripts/check_docker_context.py build/track_a/service
	$(UV) run python scripts/dump_seed.py --track b --seed seed:search --out $(TRACK_B_SEED)
	$(UV) run topoforge emit $(TRACK_B_SEED) --out build/track_b --track b --no-gate
	$(UV) run python scripts/check_docker_context.py build/track_b/service

docker-build: docker-context
	$(DOCKER) build -t $(IMAGE_A) build/track_a/service

# AC-3.4: build the emitted image and prove its healthcheck and /v1/run answer. The second run
# overrides TF_PORT, which is what proves the image reads the port from the environment instead
# of pinning it in the CMD line.
docker-check: docker-build
	@set -e; \
	trap '$(DOCKER) stop topoforge-check topoforge-check-port >/dev/null 2>&1 || true' EXIT; \
	$(DOCKER) run --rm -d --name topoforge-check -p $(DOCKER_PORT):8000 $(IMAGE_A) >/dev/null; \
	for i in $$(seq 1 30); do \
		if curl -fsS localhost:$(DOCKER_PORT)/healthz >/dev/null 2>&1; then break; fi; sleep 1; \
	done; \
	curl -fsS localhost:$(DOCKER_PORT)/healthz; echo; \
	curl -fsS -X POST localhost:$(DOCKER_PORT)/v1/run -H 'content-type: application/json' \
		-d '{"input": {"context": "Invoice 2026-001 for 1,250,000 KRW"}}' | head -c 400; echo; \
	status=unknown; for i in $$(seq 1 15); do \
		status=$$($(DOCKER) inspect -f '{{.State.Health.Status}}' topoforge-check); \
		if [ "$$status" = healthy ]; then break; fi; sleep 2; \
	done; \
	echo "healthcheck: $$status"; test "$$status" = healthy; \
	$(DOCKER) run --rm -d --name topoforge-check-port -e TF_PORT=9000 \
		-p $$(($(DOCKER_PORT) + 1)):9000 $(IMAGE_A) >/dev/null; \
	for i in $$(seq 1 30); do \
		if curl -fsS localhost:$$(($(DOCKER_PORT) + 1))/healthz >/dev/null 2>&1; then break; fi; \
		sleep 1; \
	done; \
	curl -fsS localhost:$$(($(DOCKER_PORT) + 1))/healthz; echo " (TF_PORT=9000)"; \
	$(DOCKER) run --rm --entrypoint sh $(IMAGE_A) -c 'test ! -d /app/tests && test ! -f /app/.env'; \
	echo "image excludes tests/ and .env"

# Track B: the 12,000-document corpus and its searcher have to answer from inside the image,
# and nothing else has to be installed for them to do it.
docker-check-b: docker-context
	$(DOCKER) build -t $(IMAGE_B) build/track_b/service
	$(DOCKER) run --rm $(IMAGE_B) python -c 'from tools.runbook_search import search_runbook; m = search_runbook("checkout-api disk full")["matches"]; assert m, "no matches"; print("runbook tool ok:", m[0]["runbook_id"], m[0]["title"])'
	$(DOCKER) run --rm $(IMAGE_B) python -c 'from tools import build_tool_registry; assert "runbook_search" in build_tool_registry().names(); print("tool registry ok")'

# Real endpoint in the same image: put TF_PROVIDER_MODE=real, TF_BASE_URL and TF_API_KEY (or
# TF_API_KEY_FILE) in $(ENV_FILE), then `make docker-run PROVIDER_MODE=real`. --env-file keeps the
# key out of the shell history.
docker-run: docker-build
	$(DOCKER) run --rm -it -p $(PORT):8000 \
		$(if $(wildcard $(ENV_FILE)),--env-file $(ENV_FILE),) \
		-e TF_PROVIDER_MODE=$(PROVIDER_MODE) $(IMAGE_A)

docker-up: docker-context
	cd build/track_a/service && $(COMPOSE) up --build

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
	@echo "Docker: make docker-context (no daemon) / make docker-check (needs a daemon)"
	@echo "Evidence: docs/phase3-verification.md, docs/docker-verification.md"
	@echo "Reproduce everything with: make check && make gate && make evolve"

clean:
	rm -rf build runs bench .pytest_cache .ruff_cache .mypy_cache
