# Phase 2 — 진화 엔진·ASHA·MAP-Elites 검증 기록

| 항목 | 값 |
|---|---|
| 실행일 | 2026-12-14 |
| 범위 | `mutator/**`, `eval/**`, `archive/**`, `evolution/**`, `config.py`, `seeds.py`, `cli.py`(evolve/archive/pareto), `benchmarks/track_a/dataset.py`(dev), `.importlinter`, `Makefile`, `tests/**` |
| 실행 환경 | Python 3.12 · pydantic 2.x · ruff · mypy --strict · pytest · import-linter 2.17 |
| 국면 | [T0] 구조 검증 (fixture). 이 문서의 숫자는 **성능 주장이 아니다** — `provider_mode=fixture` |

## 1. 재현 명령

```bash
cd projects/topoforge
uv sync
uv run pytest                                        # 319 passed
uv run ruff check . && uv run ruff format --check .   # errors 0 / unchanged
uv run mypy --strict src                             # no issues (53 files)
uv run lint-imports && uv run python scripts/check_no_graph_frameworks.py src

# 진화 1회 (fixture, 기본값: dev 120건 · 20세대)
uv run topoforge evolve --generations 20 --out runs
uv run topoforge archive ls <run_id>
uv run topoforge pareto <run_id>
```

## 2. 무엇이 붙었나

| 모듈 | 책임 |
|---|---|
| `mutator/base.py` | `Mutation`/`Crossover` Protocol, `MutationContext`, **불변식 게이트**(`validate_graph` error 0 + `max_nodes`), `stamp()`로 `content_hash`·`lineage` 갱신 |
| `mutator/structural.py` | `S-1.insert_verifier`, `S-2.parallelize`, `S-3.prune`, `S-4.tier_swap` |
| `mutator/crossover.py` | `C-1.subtree_swap` — 시그니처 `(입력 포트·타입, exit 포트·타입, 노드 수)`가 같은 절단점만 교차 |
| `mutator/selection.py` | tournament(k=3), elitism, content_hash 중복제거 |
| `eval/runner.py` | 게놈 × 항목 실행, 항목별 실패 회계(하드니스 오류도 **실패 항목**), 스키마 위반 계량 |
| `eval/metrics.py` | `Metrics`(항상 `provider_mode`+`n_items`), nearest-rank p95, fitness, SLA, CI |
| `eval/scheduler.py` | ASHA — paired subset, rung별 생존, 최종 후보 k회 반복 + CI 겹치면 cost→p95 |
| `eval/cache.py` | `(genome, item, provider_mode, seed, repetition)` 결과 캐시 |
| `eval/budget.py` | `max_item_evals` / `max_usd` / `max_usd_per_generation` 가드, `truncated` 기록 |
| `archive/map_elites.py` | 로그빈 8×8 (정수 인덱스 키), 사전식 교체, JSON 직렬화, 캘리브레이션 |
| `archive/pareto.py` | 3목적 비지배 집합, `sla_satisfied`, objective별 emit 대상 선택 |
| `evolution/engine.py` | 세대 루프: 시드 → 변이/교차 → ASHA → 아카이브 → 정지 조건 → 아티팩트 |
| `config.py` | `topoforge.toml` 로더(기본값은 `provider_mode="fixture"`) |

## 3. 검증 결과

### 3.1 정적 검증 · 테스트

```text
319 passed in 33.6s
ruff check: All checks passed / ruff format --check: unchanged
mypy --strict src: Success: no issues found in 53 source files
lint-imports: 4 kept, 0 broken (ir-is-pure / layers / eval-does-not-mutate / mutator-stays-pure)
check_no_graph_frameworks: OK
```

| 파일 | 테스트 수 |
|---|---|
| `tests/unit/mutator/test_structural.py` | 11 |
| `tests/unit/mutator/test_crossover.py` | 4 |
| `tests/unit/mutator/test_selection.py` | 4 |
| `tests/unit/eval/test_metrics.py` | 9 |
| `tests/unit/eval/test_runner.py` | 7 |
| `tests/unit/eval/test_cache.py` | 4 |
| `tests/unit/archive/test_map_elites.py` | 9 |
| `tests/unit/archive/test_pareto.py` | 7 |
| `tests/unit/test_config.py` | 6 |
| `tests/unit/test_seeds.py` | 9 (Phase 2 시드 4개 추가) |
| `tests/integration/test_mutation_fuzz.py` | 5 |
| `tests/integration/test_asha.py` | 7 |
| `tests/integration/test_budget_guard.py` | 5 |
| `tests/integration/test_reproducibility.py` | 3 |
| `tests/integration/test_evolve.py` | 6 |
| 기존 테스트(Phase 1 + 추가된 시드·dev 테스트) | 232 |
| **합계** | **319** |

### 3.2 AC 상태

| AC | 기준 | 상태 | 증거 |
|---|---|---|---|
| AC-2.1 | 변이 1,000회 예외 0, 폐기율 < 50% | **T0 통과** — 1,000회 적용, 예외 0, 수용 697 / 폐기 30.3% (`not_applicable` 141, `max_nodes` 162) | `tests/integration/test_mutation_fuzz.py` |
| AC-2.2 | 모든 변이 결과가 `validate_graph` 통과 또는 코드 있는 진단 | **T0 통과** — 수용된 697개 전부 error 0. 게이트가 `V-12` 후보를 `invalid_graph`로 거부하는 실패 케이스 테스트 포함 | `tests/unit/mutator/test_structural.py::test_the_invariance_gate_rejects_an_invalid_candidate_with_codes` |
| AC-2.3 | ASHA 항목-평가 ≤ 45%로 같은 best (dev, 5시드) | **T0 통과** — 18개체 × 120문항, 전량 2,160 대비 936 = **43.3%**, Phase 2·Phase 3 두 후보군 각 5시드 모두 전량 평가와 같은 best | `tests/integration/test_asha.py` (10 파라미터, 후보군 × 시드) |
| AC-2.4 | 증분 탐색 best `pass_rate` ≥ 최고 시드 +15%p (5시드 평균) | **미검증 [T2 필요]** — 엔진·베이스라인·리포트 경로는 완료. 실 제공자 실행 없이는 수치를 만들지 않는다 | `report.md §2`가 시드 베이스라인과 변화량을 기록(현재 fixture) |
| AC-2.5 | 아카이브 8×8 ≥ 8칸, `pareto.json` ≥ 3 | **메커니즘 T0 통과 / 규모 미충족** — 합성 메트릭으로 16칸·프론트 4개를 단위 테스트로 고정. fixture 20세대 실행은 7/64칸·프론트 1개(비용이 0이라 cost bin이 한 칸에 붕괴) | `tests/unit/archive/*`, `runs/phase2-milestone-fixture/archive/archive.json` |
| AC-2.6 | 동일 시드 재실행 시 `genome_id`·`pass_rate` 동일 | **T0 통과** — 세대별 best id·pass_rate·아카이브 엘리트·파레토 구성원 동일(지연은 벽시계라 비교 대상 제외) | `tests/integration/test_reproducibility.py` |
| AC-2.7 | 예산 초과 시 중단 + `budget_truncated: true` | **T0 통과** — `max_item_evals`에서 중단, `manifest.budget.tripped="max_item_evals"`, `report.md §5`에 `budget_truncated true`, 산출물 유지, CLI exit 2 | `tests/integration/test_budget_guard.py` |
| AC-2.8 | 5시드 중 1개 Track A dev `pass_rate ≥ 0.85` (실측) | **미검증 [T2 필요]** — 키·예산 승인 없이는 실행하지 않는다 | — |

### 3.3 20세대 마일스톤 실행 (fixture)

```text
uv run topoforge evolve --generations 20 --out runs --run-id phase2-milestone-fixture
run phase2-milestone-fixture -> runs/phase2-milestone-fixture
  best g_59864c9a32132606
  pass_rate 0.000  p95 1.9 ms  cost $0.000000
  provider_mode fixture  n_items 120  item_evals 23792
  archive 7/64  pareto 1
  budget_truncated false
  elapsed 28.5s
```

해석: 루프는 20세대·23,792 항목-평가를 예산 안에서 돌고 아티팩트를 남긴다. `pass_rate 0.000`은
`FixtureProvider`가 스키마만 맞는 무의미한 값을 내기 때문이며 **보고 금지 대상**이다(AGENTS §6.1).
비용이 0이라 cost 축이 한 칸에 몰려 아카이브 커버리지가 7칸에 그친다 — 8칸 이상은 실 제공자
실행에서만 의미가 있다.

## 4. 검증하지 못한 것 / 가정

1. **AC-2.4 · AC-2.8 (T2)**: 실 제공자 호출은 `TF_ALLOW_REAL=1` + 비용 상한 승인이 필요하다.
   이번 작업은 엔진·아티팩트 경로까지만 완료했고, 성능 수치를 fixture로 대체하지 않았다.
2. **샌드박스 격리(SPEC §5.7)**: 별도 프로세스·rlimit·egress 프록시는 Phase 2 범위 밖으로 두고
   평가는 in-process로 실행한다(리포트 §6에 매 실행 기록).
3. **`S-5.early_exit`, `S-7.decompose`**: 런타임에 분기 병합 노드가 없다(건너뛴 브랜치가 있으면
   join이 시작될 수 없다). 지금 넣으면 검증은 통과하되 의미가 조용히 달라지는 그래프가 나온다.
   Phase 3에서 join 의미 확장과 함께 넣는다. `S-6.add_retrieval`도 툴 레지스트리가 평가에
   연결된 뒤에 붙인다.
4. **`seed:router` (SPEC §5.2)**: 같은 이유로 보류. 대신 `seed:naive`·`seed:parallel`을 추가해
   진화가 비용·지연·구조 스펙트럼에서 출발하게 했다.
5. **dev 스플릿**: 120건을 커밋하지 않고 `DEV_SEED`에서 결정적으로 생성한다(`data/dev.jsonl`이
   있으면 그것을 읽는다). 코드 PR에 데이터를 섞지 않기 위한 선택이며, `dataset_sha256`이
   manifest에 남아 어느 데이터로 쟀는지 고정된다.
