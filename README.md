# TopoForge

TopoForge takes a customer's evaluation dataset and SLA constraints and searches for an agent
workflow DAG, then emits the chosen topology as a **standalone `asyncio` + FastAPI service** —
no LangGraph, no LangChain, no runtime library to learn.

```text
TopologyGenome (typed DAG)  →  asyncio executor  →  emit  →  bootable FastAPI service
seeds → mutate (S-1..S-7, R-1..R-4, C-1) → behaviour probe → ASHA rungs → MAP-Elites (cost × latency) → pareto.json
```

Two benchmarks pull in opposite directions, which is the claim the engine has to earn:

| | Track A — 금융/컴플라이언스 추출 | Track B — 실시간 장애 트리아지 |
|---|---|---|
| 컨텍스트 | 20k~60k 토큰 | 2k~4k 토큰 |
| 지연 예산 | 20 s | 3 s (p95, 순차) |
| 병목 | 정확도·근거 | 지연·비용 |
| 최적 구조(예상) | 깊게: 추출 → 검증 → repair | 얇게: 라우터 → 검색 → 단일 small LLM → 규칙 검증 |

## Architecture

One loop, then one compile step: the track's dataset and SLA decide what a genome is worth, the
search runs under a budget, and the winner is compiled into a service that does not depend on
TopoForge at run time.

```mermaid
flowchart LR
    SEED["Seeds → IR<br/>typed DAG · 6 node kinds"]
    MUT["Mutator<br/>S-1..S-7 · R-1..R-4 · C-1"]
    PROBE["Behaviour probe<br/>one per way of answering"]
    ASHA["ASHA evaluator<br/>rung 10 → 30 → 100%"]
    MAP["MAP-Elites<br/>cost × p95 → Pareto"]
    EMIT["JIT emitter<br/>codegen + 8-step gate"]
    SVC["Standalone service<br/>topoforge import 없음"]

    SEED --> MUT --> PROBE --> ASHA --> MAP
    MAP -->|"선택한 genome"| EMIT -->|"8/8 pass"| SVC
    ASHA -. "실패 트레이스 · selection" .-> MUT
    EMIT -. "step skip" .-> EVID["emit_verified=false<br/>emission_manifest.json"]
```

### What the picture leaves out

- **IR is pure.** `src/topoforge/ir/` imports stdlib and pydantic only (an import-linter contract);
  no I/O, clock, RNG or network. Every mutation returns a child that must pass the same static
  validation before it is evaluated, so an invalid genome never reaches the evaluator.
- **Reflective mutation needs evidence.** R-1..R-4 read the failure traces of the best genome's
  final rung; with no evidence the operator returns `None` instead of guessing. Under `real` the
  provider may propose the correction, but the operator still enforces its caps and falls back to
  a fixed sentence.
- **The budget is spent in rungs, not sweeps.** ASHA runs 10% → 30% → 100% with η=3 on paired
  subsets, so rivals are always compared on the same items. A rung cuts on **every item its
  candidates have been measured on in this run**, not just the current subset — the earlier items
  were already paid for, and a 20-item first rung otherwise decides the run on `genome_id` order —
  and no non-final rung cuts below `finalists` (3), so the three-way CI comparison actually runs.
  Only final-rung metrics enter the archive: a genome measured on 10% of the dev set is not
  comparable with one measured on 100%.
- **A generation is probed for behaviour before it is evaluated.** A structural edit can decorate an
  answer path without changing it — a second verifier on a schema the model already satisfies, a
  vote over replicas that agree, a field split that merges back — so distinct `content_hash` values
  still *execute* the same way (18 candidates, 4-5 distinct outcomes on Track A dev). Each generation
  is walked twice as wide as its slots, each candidate is fingerprinted on the head of ASHA's own
  first rung, and one representative per fingerprint survives. Because those are the same items the
  first rung re-measures, the kept candidates' probe rows are cache hits there: the probe costs the
  candidates it dropped, and `manifest.json` records `probed / behaviours / kept / dropped` per
  generation. `[diversity] probe_items = 0` turns it off.
- **The archive is deterministic.** Cells are integer log-cost × log-latency bins per track (8 × 8
  by default) and replacement is lexicographic (SLA, fitness, cost, p95, genome hash). The Pareto
  set is drawn from SLA-satisfying elites, and says `sla_satisfied: false` when none qualifies.
- **Emission is a compile, not a wrapper.** `emit` generates `build/<track>/service/**` — asyncio
  executor + FastAPI, no `topoforge` import, no graph framework — then runs the 8-step gate
  (ruff, ruff-format, mypy --strict, pytest, dependency check, boot + `/healthz`, contract, five
  real-provider runs). A step that did not run is recorded as `skip`, never as a pass, so
  `emit_verified` stays `false` without a real run. A tool the genome names travels with it:
  `service/tools/` carries the implementation and its corpus (the Track B runbook search and its
  12,000 documents), so the delivered service needs neither the engine nor a network to answer.
- **Every number carries its `provider_mode`.** `fixture` describes structure only, and
  `scripts/verify_claims.py` re-checks that mechanically in the reports.

## Quickstart

`make quickstart` runs the whole thing from a clean clone (AC-3.8):

```bash
make quickstart
```

or step by step:

```bash
uv sync

# 1. Static checks on a genome (exit 1 on any error diagnostic)
uv run topoforge validate seeds/track_a/seed_verified.json

# 2. Emit the hand-written seed and run the emit gate (exit 3 unless the gate verifies)
uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a

# 3. Boot the emitted service and call it
uv run topoforge serve --service build/track_a/service
curl -s localhost:8000/healthz
curl -s -X POST localhost:8000/v1/run \
  -H 'content-type: application/json' \
  -d '{"input": {"context": "Invoice 2026-001 for 1,250,000 KRW"}}'
```

```bash
make check      # ruff + format + import contracts + no-framework check + mypy + pytest
make gate       # emit + 8-step gate (step 8 needs TF_ALLOW_REAL=1 and TF_API_KEY)
make docker-context # no daemon: check what the image build would carry (both tracks)
make docker-check   # build the emitted image, assert its healthcheck and /v1/run (needs Docker)
```

Evolve and read the archive (`fixture` provider by default — no spend, no accuracy claim):

```bash
uv run topoforge evolve --generations 20 --out runs
uv run topoforge archive ls <run_id>     # MAP-Elites grid
uv run topoforge pareto <run_id>         # non-dominated set, with provider_mode on every row

# Track B: the SLA (p95 ≤ 3 s, $0.002/run) and the 12-cause enum come from the track
uv run topoforge evolve --track b --generations 20 --out runs

# Measure on heldout (the only command allowed to read that split) and write bench/
uv run topoforge bench --track b --split heldout --run <run_id>
uv run topoforge bench-compare runs/<a_run> runs/<b_run>   # report.md + pareto.svg + compare.json
uv run python scripts/verify_claims.py                     # every number needs its provider_mode
uv run python scripts/reflective_ablation.py --seeds 5      # R-1..R-4 on vs off
```

`bench-compare` is the one command that turns two runs into something a reviewer reads:

```bash
uv run topoforge bench-compare runs/<a_run> runs/<b_run> --report-dir bench/compare
uv run topoforge bench-compare runs/<a_run> runs/<b_run> --x-axis latency   # x = p95 instead of cost
```

It writes three files into `bench/compare/` (or `--report-dir`):

| file | what it holds |
|---|---|
| `report.md` | the single-prompt baseline (`seed:naive`) against the evolved graph and the Pareto candidates, the dominated candidates with the frontier member that beats them, and the §8.3 structure comparison. Every row carries `provider_mode`, `n_items` and an evidence tier: `[T0]` fixture/simulated, `[T1]` replay, `[T2]` real. |
| `pareto.svg` | the Pareto chart: one panel per track, x = cost (or p95 with `--x-axis latency`), y = pass_rate, frontier as a staircase, baseline square, emitted genome diamond, dominated candidates as hollow circles, and a tooltip with each point's conditions. Standard library only — no plotting dependency, and it renders in a README. |
| `compare.json` | the same rows, machine-readable. |

The baseline is what the evolution run measured for `seed:naive` on its full split and wrote to
`runs/{run_id}/artifacts/baselines.json`; a run from before that file existed is reported as
"baseline not recorded" rather than compared against an invented number. §1 of `report.md` prints
a pass_rate only when both runs were `real` — a `fixture` comparison is a structure comparison, and
`scripts/verify_claims.py` checks that mechanically.

## Docker

The emitted service ships its own image: multi-stage `python:3.12-slim`, uid 10001, no build
tools in the final layer, `HEALTHCHECK` on `/healthz`, and `CMD ["python", "main.py"]` so
`TF_HOST`/`TF_PORT` decide where it listens. The build context is `build/<track>/service/`:
`.dockerignore` keeps `tests/`, `artifacts/`, `.env` and key files out, while the Track B tool
bundle (`tools/` and its 12,000-document corpus) stays in.

```bash
make docker-context   # no daemon needed: what the image would carry (both tracks)
make docker-check     # build, boot, /healthz, /v1/run, health status, TF_PORT override
make docker-check-b   # Track B: the bundled runbook search answers inside the image
```

Fixture mode — no key, no network:

```bash
make docker-build
docker run --rm -p 8000:8000 topoforge-service:check
```

Real endpoint: the same image, only `TF_BASE_URL` and the key change (D-1). The URL carries the
path — a bare host is not enough:

```bash
# .env is git-ignored and .dockerignore'd, so the key never reaches a layer
cat > .env <<'EOF'
TF_PROVIDER_MODE=real
TF_BASE_URL=https://api.openai.com/v1     # or http://vllm:8000/v1, https://gw.internal/openai/v1
TF_API_KEY=sk-...
EOF
make docker-run PROVIDER_MODE=real ENV_FILE=.env

# or let compose read .env itself (build/<track>/service/docker-compose.yml is emitted too)
make docker-up

# or keep the key out of `docker inspect` as well: mount it and point TF_API_KEY_FILE at it
docker run --rm -p 8000:8000 \
  -e TF_PROVIDER_MODE=real -e TF_BASE_URL=http://vllm:8000/v1 \
  -e TF_API_KEY_FILE=/run/secrets/tf_api_key \
  -v "$PWD/tf_api_key:/run/secrets/tf_api_key:ro" topoforge-service:check
```

The container's first log line says which endpoint is in effect without printing the key:

```text
INFO topoforge.service provider mode=real base_url=http://vllm:8000/v1 key_source=file listen=0.0.0.0:8000
```

`TF_PORT=9000` moves the listener and the healthcheck together (`docker-compose.yml` publishes
`${TF_PORT}`), so publish the same port on the host: `-p 9000:9000 -e TF_PORT=9000`.

`docs/docker-verification.md` records what a machine without a Docker daemon can still prove
about this image, and exactly what it cannot.

## What is where

| Path | Role |
|---|---|
| `src/topoforge/ir/` | `TopoType` lattice, six node kinds, graph, genome, static validation, pydantic/JSON-schema generation |
| `src/topoforge/runtime/` | framework-free executor, provider adapters, tracing, cost, FastAPI factory — **copied into emitted services** |
| `src/topoforge/emitter/` | code generation, emit gate (8 steps), emission manifest, `EVAL_REPORT.md` |
| `src/topoforge/mutator/` | structural (S-1..S-7), reflective (R-1..R-4), crossover (C-1), selection; validates every child |
| `src/topoforge/eval/` | dataset adapter, in-process or sandboxed runner, metrics, cache, budget guard, ASHA scheduler (accumulated-evidence cut, `finalists` floor) |
| `src/topoforge/archive/` | MAP-Elites grid (log cost × latency bins) and Pareto extraction; sub-bin p95 differences defer to the genome hash so a rerun keeps the same elite |
| `src/topoforge/evolution/` | generation loop, the behavioural probe (`diversity.py`) and the widening it needs, per-track wiring, `bench`, the `bench-compare` report and its stdlib Pareto chart (`pareto_chart.py`), artifacts (`runs/{run_id}/`) |
| `src/topoforge/config.py` | `topoforge.toml` loader; defaults are `provider_mode="fixture"` |
| `src/topoforge/benchmarks/track_a/` | Track A schema, synthetic golden + dev sets and the pure field-level scorer |
| `src/topoforge/benchmarks/track_b/` | incident schema (12 causes), synthetic generator, 12k runbook corpus + BM25 tool, scorer, simulated stand-in |
| `src/topoforge/cli.py` | `validate` / `evolve` / `archive ls` / `pareto` / `bench` / `bench-compare` / `emit` / `serve` / `version` |
| `scripts/` | claim checker, reflective ablation, framework-import guard, Docker context check, seed dump |
| `seeds/track_a/` | hand-written `seed:verified` genome (synthetic, no customer data) |
| `tests/` | unit, integration (IR → runtime → emit → run), conformance (emitted contract) |

## Configuration (D-1)

One provider adapter covers OpenAI, vLLM, Ollama and in-house gateways: set `TF_BASE_URL` and
`TF_API_KEY` (and `TF_PROVIDER_MODE=real`). Keys live only in `.env`, never in code, logs, or
artifacts; `manifest` records `api_key_present`, never the key.

`TF_API_KEY_FILE` reads the same key from a mounted file (`/run/secrets/tf_api_key`); `config.py`
uses it only when `TF_API_KEY` is empty, and the boot log reports `key_source` instead of the key.
The emitted service reads `TF_*` names only — `OPENAI_API_KEY` is forwarded by the emit gate's
real-provider step, not read by the service. A gateway that answers with its own model id (vLLM,
Ollama) is charged at the rate of the model the policy asked for, with a warning; add that model
to the table in `runtime/cost.py` for an exact number.

`--provider-mode` has four values: `fixture` (schema-only answers), `simulated` (a deterministic
triage stand-in with a modelled defect rate, for structure experiments), `replay` (recorded
answers) and `real`. Only `real` may be quoted as accuracy, latency or cost.

`[diversity]` holds the candidate probe: `probe_items` (default 8, `0` turns the probe off and
restores "evaluate every structurally distinct mutant"), `width_factor` and `width_min` (how much
wider than the population a generation is walked). `[asha] finalists` is both the last rung's
comparison width and the floor the probe refills to — a pool of one cannot breed.

## Evidence, not adjectives

Every claim about behaviour comes with a file: `artifacts/emission_manifest.json` records each
gate step and its log, and `EVAL_REPORT.md` labels every number with its `provider_mode`.
`fixture` results describe **structure**; they are never reported as accuracy, latency or cost.
Without a real-provider run (`TF_ALLOW_REAL=1`, `TF_API_KEY`), `emit_verified` stays `false`.

The same rule governs evolution, bench and the comparison: `runs/{run_id}/report.md`,
`pareto.json`, `bench/bench-*/report.md`, `bench/compare/report.md` (and the chart's tooltips) and
`manifest.json` carry `provider_mode` and `n_items` next to every number, and `manifest.json` also
records what the probe did per generation (`diversity[]`: probed, behaviours, kept, dropped,
item_evals) with each dropped candidate written to `mutations_rejected.jsonl` as
`duplicate_behaviour`.
`scripts/verify_claims.py` re-checks that mechanically, and a run that stops on budget keeps its
results with `budget_truncated: true` instead of pretending to have finished.

## Status

Phase 1 (IR, runtime, emitter, Track A scorer, CLI, gate), Phase 2 (structural mutation, ASHA,
archive) and Phase 3 (reflective mutation, Track B, branch merge, bench, sandbox) are implemented;
Track A/B real-provider numbers stay `[T2]` until they are measured with a real key. See
`docs/phase3-verification.md` for the current record — §3.8 for the ASHA cut, §3.10 for the
behavioural probe and its 60-seed before/after — including what is **not** verified, and
`docs/docker-verification.md` for the image: build context, env passthrough and what still needs a
Docker daemon.
