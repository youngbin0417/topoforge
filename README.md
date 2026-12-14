# TopoForge

TopoForge takes a customer's evaluation dataset and SLA constraints and searches for an agent
workflow DAG, then emits the chosen topology as a **standalone `asyncio` + FastAPI service** —
no LangGraph, no LangChain, no runtime library to learn.

Phase 1 delivers the vertical slice that makes that claim concrete:

```text
TopologyGenome (typed DAG)  →  asyncio executor  →  emit  →  bootable FastAPI service
```

## Quickstart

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
```

## What is where

| Path | Role |
|---|---|
| `src/topoforge/ir/` | `TopoType` lattice, six node kinds, graph, genome, static validation, pydantic/JSON-schema generation |
| `src/topoforge/runtime/` | framework-free executor, provider adapters, tracing, cost, FastAPI factory — **copied into emitted services** |
| `src/topoforge/emitter/` | code generation, emit gate, emission manifest, `EVAL_REPORT.md` |
| `src/topoforge/benchmarks/track_a/` | Track A schema, synthetic golden set and the pure field-level scorer |
| `src/topoforge/cli.py` | `validate` / `emit` / `serve` / `version` |
| `seeds/track_a/` | hand-written `seed:verified` genome (synthetic, no customer data) |
| `tests/` | unit, integration (IR → runtime → emit → run), conformance (emitted contract) |

## Configuration (D-1)

One provider adapter covers OpenAI, vLLM, Ollama and in-house gateways: set `TF_BASE_URL` and
`TF_API_KEY` (and `TF_PROVIDER_MODE=real`). Keys live only in `.env`, never in code, logs, or
artifacts; `manifest` records `api_key_present`, never the key.

## Evidence, not adjectives

Every claim about behaviour comes with a file: `artifacts/emission_manifest.json` records each
gate step and its log, and `EVAL_REPORT.md` labels every number with its `provider_mode`.
`fixture` results describe **structure**; they are never reported as accuracy, latency or cost.
Without a real-provider run (`TF_ALLOW_REAL=1`, `TF_API_KEY`), `emit_verified` stays `false`.

## Status

Phase 1 (IR, runtime, emitter, Track A scorer, CLI, gate) is implemented. Phase 2 (mutation, ASHA, archive) and
Phase 3 (reflective mutation, Track B, Docker hardening) follow `SPEC.md` §12.
See `docs/phase1-runtime-emitter-verification.md` for the verification record.
