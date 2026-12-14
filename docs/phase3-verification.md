# Phase 3 — 반성 변이 · 2트랙 대조 · 서비스 하드닝 검증 기록

| 항목 | 값 |
|---|---|
| 실행일 | 2026-12-14 |
| 범위 | `mutator/reflective.py`·`mutator/reflection.py`(신규), `mutator/structural.py`(S-5·S-7), `runtime/executor.py`(분기 병합·verifier repair), `seeds.py`(`seed:router`·Track B 시드 4종), `benchmarks/track_b/**`(신규), `eval/{dataset,runner,results,sandbox,worker,simulated}.py`, `evolution/{engine,bench,reflection,tracks}.py`, `cli.py`(`bench`, `bench-compare`), `scripts/{reflective_ablation,verify_claims}.py`, `config.py`, `archive/map_elites.py`, `Makefile`, `docs/**` |
| 실행 환경 | Python 3.12 · pydantic 2.x · ruff · mypy --strict · pytest 9 · import-linter 2.17 · Docker **없음** |
| 국면 | **[T0] 구조 검증** — 이 문서의 pass_rate·p95·cost는 `fixture`/`simulated` 라벨이며 성능 주장이 아니다 (AGENTS §6.1) |

## 1. 재현 명령

```bash
cd projects/topoforge
uv sync
uv run pytest                                        # 410 passed in 68.6s
uv run ruff check . && uv run ruff format --check .   # errors 0 / 137 files unchanged
uv run mypy --strict src                             # no issues (67 files)
uv run lint-imports                                  # 4 contracts kept
uv run python scripts/check_no_graph_frameworks.py src

uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a   # 8단계 gate
uv run topoforge evolve --track a --generations 3 --out runs --run-id phase3-a
uv run topoforge evolve --track b --generations 2 --provider-mode simulated --out runs --run-id phase3-b
uv run topoforge bench --track a --split heldout --run phase3-a
uv run topoforge bench --track b --split heldout --run phase3-b --provider-mode simulated
uv run topoforge bench-compare runs/phase3-a runs/phase3-b
uv run python scripts/verify_claims.py
uv run python scripts/reflective_ablation.py --seeds 5 --generations 3 --items 40
```

`make` 바이너리가 없는 환경이라 위 명령을 직접 실행했다(`Makefile`의 대상은 같은 명령이다).

## 2. 무엇이 붙었나

| 모듈 | 책임 |
|---|---|
| `mutator/reflection.py` | `FailureTrace`·`TraceSpan`·`ReflectionEvidence` — 반성 변이가 읽는 유일한 입력 (프롬프트·문서 본문 없음) |
| `mutator/reflective.py` | `R-1.prompt_patch`, `R-2.schema_repair`, `R-3.structure_repair`, `R-4.context_augment` + `REFLECTIVE_MUTATIONS` |
| `mutator/structural.py` | `S-5.early_exit`(길이 라우터 + merge join), `S-7.decompose`(필드 2분할 + merge) 추가 → S-1..S-7 |
| `runtime/executor.py` | merge/first_ok join은 1개 입력으로도 시작, vote/quorum은 2개 이상 유지 / `on_fail="repair"` 1회 한정 복구 호출 |
| `seeds.py` | `seed:router`(A), Track B 시드 4종(`seed:naive`/`seed:verified`/`seed:router`/`seed:search`) |
| `benchmarks/track_b/` | 12-cause 스키마, 합성 생성기(dev 180·heldout 120·golden 20), 러너북 12,000건 + BM25 검색 툴, 채점기·macro-F1, SLA 값 |
| `eval/sandbox.py`·`eval/worker.py` | 항목당 서브프로세스 + `RLIMIT_AS/CPU/NOFILE/FSIZE`, env 화이트리스트, HOME 재부여, 초과·크래시는 `harness_error` |
| `eval/simulated.py` | `provider_mode="simulated"` — 라벨을 읽고 결함률을 모델링한 결정적 대역(모델 아님) |
| `evolution/tracks.py` | 트랙별 SLA·시드·툴 배선 |
| `evolution/reflection.py` | real 모드 반성: 제공자에게 교정 문장을 받아 `reflection_hints`로 전달(캡·검증은 연산자가) |
| `evolution/bench.py` | `topoforge bench`, `bench-compare`, 구조 대조(§8.3) |
| `scripts/reflective_ablation.py` | R 계열 on/off 비교(5시드, 평균±95% CI) |
| `scripts/verify_claims.py` | 리포트 수치에 `provider_mode`/`n_items` 태그 강제, §1의 비-real 수치 거부 |

## 3. 검증 결과

### 3.1 정적 검증 · 테스트

```text
410 passed in 68.60s
ruff check: All checks passed / ruff format --check: 137 files already formatted
mypy --strict src: Success: no issues found in 67 source files
lint-imports: 4 kept, 0 broken (ir-is-pure / layers / eval-does-not-mutate / mutator-stays-pure)
check_no_graph_frameworks: OK: no graph-framework imports
```

| 파일 | 내용 |
|---|---|
| `tests/unit/mutator/test_reflective.py` (17) | 증거 없으면 R 전부 `None`, 근거 문자열·상한(노드당 3패치·성장 예산)·real 힌트 우선, R-2 필드당 1회, R-3 3건 미만 거부·기존 verifier 승격, R-4 툴 없으면 거부·노드당 1회, 결정성 |
| `tests/unit/mutator/test_structural.py` (+4) | S-5 분기·merge·tier 하향, S-5 전제(medium 이상), S-7 필드 분할·merge, S-7 전제(any 소비자) |
| `tests/unit/runtime/test_executor.py` (+5) | merge join이 1브랜치로 시작, vote join은 2브랜치 필요, repair 1회 성공/실패/제공자 없음 |
| `tests/unit/benchmarks/test_track_b_scoring.py` (12) | 손계산 케이스·macro-F1 손계산·failure_class 매핑·SLA 값 |
| `tests/unit/benchmarks/test_track_b_dataset.py` (10) | 스플릿 크기·결정성·알림에 원인 누출 없음·heldout 어휘 다름·러너북 12,000건·검색이 골드 top-1 |
| `tests/integration/test_track_b_bench.py` (8) | heldout 경계, 시드 검증, Track B evolve, bench 리포트 + `verify_claims`, `bench-compare`, CLI |
| `tests/integration/test_sandbox.py` (3, `-m sandbox`) | 샌드박스 == in-process, 1ms 데드라인 → `harness_error`(성공 계산 금지), 직렬화 불가 제공자 거부 |
| `tests/unit/test_verify_claims.py` (5) | 태그 없는 표 거부, §1의 fixture 수치 거부, 깨끗한/real 리포트 통과 |
| `tests/unit/eval/test_scheduler.py` (3, 신규) | 누적 증거로 컷, `finalists` 하한 유지, 마지막 부분집합 승자를 union이 이기는지 (§3.8) |
| `tests/integration/test_asha.py` (±10) | AC-2.3을 Phase 2·Phase 3 두 후보군 × 5시드로 확장 (§3.8) |

### 3.2 emit gate (AC-3.5)

`uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a` → 7단계 pass, 8단계 `skip`:

```
pass ruff / pass ruff-format / pass mypy-strict / pass pytest / pass dependencies
pass boot (421 ms) / pass contract-3 / skip real-run-5 (needs TF_ALLOW_REAL=1 + TF_API_KEY)
emit_verified: false
```

`emit_verified`는 8단계가 전부 pass일 때만 true다 — skip이 하나라도 있으면 false(AC-3.5).

### 3.3 Track B — 벤치 (`simulated`, 성능 주장 아님)

`topoforge bench --track b --split heldout --run phase3-b --provider-mode simulated`
→ `bench/bench-b-heldout/report.md`

| genome | pass_rate | cause_macro_f1 | severity_exact | runbook_top1 | p95 (ms) | cost/run | provider_mode | n_items |
|---|---|---|---|---|---|---|---|---|
| `g_17a66fd7ec04c84e` | 0.700 | 0.933 | 0.892 | 0.933 | 30.9 | $0.001600 | simulated | 120 |

- 구조: `fanout → tool(runbook_search) + llm → verifier ×2` (5노드, LLM 1, tier medium).
- `sla_ok=false`는 `pass_rate 0.700 < 0.80` 때문이며, 지연·비용은 SLA 안이다(단, 지연은 in-process 측정).
- 검색 툴이 없으면 `runbook_id`를 맞힐 수 없어 4개 시드 중 검색 시드만 통과한다(측정: naive/verified/router 0.000~0.008).
- **이 숫자는 모델이 아니라 시뮬레이션 대역이 만든 값이다.** AC-3.2의 `[T2]` 판정에는 쓸 수 없다.

### 3.4 반성 변이 ablation (AC-3.3)

`uv run python scripts/reflective_ablation.py --seeds 5 --generations 3 --items 40`
→ `runs/ablation/2026-12-14T22-06-21/summary.md`

| arm | fitness 평균 | 95% CI | pass_rate 평균 | 최선 게놈의 R 연산 수 |
|---|---|---|---|---|
| with-r | 0.7900 | ±0.0720 | 0.845 | 1,2,1,3,1 |
| no-r | 0.6550 | ±0.0811 | 0.715 | 0,0,0,0,0 |

- 차이 `no-r − with-r = −0.1350` (R을 빼면 fitness가 0.135 낮다).
- 구간: with-r [0.718, 0.862], no-r [0.574, 0.736] → **0.018 겹친다.** AC-3.3이 요구하는 “CI 겹치지 않음”은 **미충족**이다.
- 시드별로는 5/5 모두 with-r이 높았지만(0.85 vs 0.675, 0.75 vs 0.575, …), 시드 1은 두 arm이 동일(0.708)했다.

### 3.5 두 트랙 구조 대조 (AC-3.7)

`topoforge bench-compare runs/phase3-a runs/phase3-b` → `bench/compare/report.md`

| 항목 | Track A (phase3-a) | Track B (phase3-b) | §8.3 예상 |
|---|---|---|---|
| 노드 수 | 1 | 5 | A 깊게 / B 얇게 |
| 깊이 | 1 | 5 | A > B |
| LLM 수 | 1 | 1 | 각 1 |
| tier | medium | medium | A medium/large · B small |
| fanout 폭 | 1 | 2 | B는 1 권장 |
| router | 없음 | 없음 | B 필요 |
| 검색 툴 | 없음 | 있음 | B 필요 |

- Track B 쪽은 “검색 툴 + 규칙 검증 + 단일 LLM”이 예상과 일치하고, router·tier·깊이는 불일치로 표시·설명된다.
- **Track A 쪽은 이 실행으로 대조할 수 없다**: `fixture` 제공자는 스키마만 지키는 값을 만들므로 pass_rate가 항상 0이고, 모든 후보의 fitness가 같아 탐색이 “가장 싼 1노드”로 수렴한다. 이는 대조표의 결함이 아니라 fixture의 한계이며, Track A의 실제 최종 구조는 `[T2]` 실행에서만 의미가 있다. 표에 그 사실을 적었다.

### 3.6 `verify_claims.py` (AC-3.6)

```
OK   bench/bench-a-heldout/report.md
OK   bench/bench-b-heldout/report.md
OK   bench/bench-b-golden/report.md
OK   bench/compare/report.md
OK: 4 report(s) checked
```

`fixture`/`simulated` 리포트의 §1에는 수치 자체가 없다(`측정하지 않음` 문장). §1에 비-real 수치를 넣으면 실패하고(단위 테스트 5건), 숫자 표에 `provider_mode`/`n_items` 열이 없어도 실패한다.

### 3.7 샌드박스 실행 (SPEC §5.7 일부)

- `Evaluator(sandbox=True)`는 항목마다 `python -m topoforge.eval.worker`를 띄운다: 별도 cwd, env 화이트리스트(`PATH/LANG/TZ/PYTHONPATH` 등), `HOME`·`TMPDIR` 재부여, `RLIMIT_AS=1.5 GiB`, `RLIMIT_CPU=2×deadline`, `NOFILE=256`, `FSIZE=64 MiB`.
- 같은 게놈·같은 항목에서 in-process와 pass_rate·항목별 통과가 동일(`test_sandbox_matches_the_in_process_answer`).
- 1 ms 데드라인 → 자식이 실패 → 항목은 `status="harness_error"`이자 **실패**로 계상(`test_a_sandbox_death_is_a_failed_item_not_a_pass`).
- real 제공자는 프로세스 경계를 넘을 수 없어 `Evaluator`가 생성 시점에 거부한다(egress 프록시는 미구현).

### 3.8 ASHA 초기 rung 동률 탈락 — 원인과 수정

같은 dev 120건·18후보·rungs 0.1/0.3/1.0에서, Phase 3 연산자 풀(S-1,S-2,S-3,S-4,S-5,S-7)로 후보를 만들면 최고 fitness 후보가 5시드 중 1시드(seed=2)에서 0.1 rung에서 떨어져 0.8417 대신 0.8250이 반환됐다. Phase 2 풀에서는 5/5였다.

**원인** — 두 결함의 조합이었다.

1. **rung마다 그 rung의 부분집합만으로 순위를 매겼다.** 생존 후보는 앞 rung에서 이미 항목을 평가받았는데 그 증거를 버리고 현재 subset만 봤다. Phase 3 풀은 최고 후보가 120건 중 **0~3건**에서만 경쟁자와 다를 만큼 근접 동률이고(18후보 중 15후보가 3건 이내 차이), 20건짜리 첫 rung에서는 16후보가 pass_rate 0.85로 **완전 동률**이 된다. 동률이면 정렬 키 `(-fitness, genome_id)`의 두 번째 항, 즉 **콘텐츠 해시 순서**로 잘린다 — 근거가 아니라 해시 순서로 최고 후보가 탈락한 것이다.
2. **`finalists`가 실제로는 도달 불가였다.** 18후보·η=3이면 18→6→2로 잘려 마지막 rung에 2후보만 도달한다. SPEC §5.8이 규정한 3후보 CI 비교(repeats·mean±95% CI·cost→p95 동점 규칙)가 애초에 실행되지 않았고, `finalists` 설정은 조용히 무시됐다.

**수정** (`src/topoforge/eval/scheduler.py`)

- 후보별로 이번 실행에서 평가한 모든 항목 행을 누적(`evidence`)하고, **각 rung의 컷을 그 누적 증거(union)에 대한 fitness로** 수행한다. 살아남은 후보는 모두 같은 항목 집합을 본 상태이므로 paired 비교 성질은 그대로이고, **추가 항목 평가는 0건**이다.
- 비최종 rung은 **최소 `finalists`명을 유지**한다. 18→6→3이 되어 마지막 rung에서 실제로 3후보를 full split으로 비교한다. 비용은 18×20+6×36+3×120 = 936 = full sweep의 43.3%로 AC-2.3의 45% 이내다.

**전후 (실제 스케줄러, 시드 1~60)**

| 후보군 | 수정 전 | 수정 후 | 5시드 | 예산 점유 |
|---|---|---|---|---|
| Phase 2 (S-1..S-4, 18후보) | 55/60 | 55/60 | 5/5 | 37.8% → 43.3% |
| Phase 3 (S-1..S-5, S-7, 18후보) | 48/60 | **57/60** | 4/5 → **5/5** | 37.8% → 43.3% |

예산은 늘었지만 늘어난 몫은 마지막 rung의 세 번째 후보(120건)이고, 그 대가로 Phase 3에서 60시드 중 9건을 더 맞힌다. 결정적 재현성(AC-2.6)은 유지된다 — 난수를 새로 쓰지 않고 시드 파생 subset만 쓴다.

**고정한 테스트**

- `tests/integration/test_asha.py`: Phase 2/Phase 3 풀 × 5시드 = 10케이스. Phase 2만 보던 것을 Phase 3 전체 연산자 풀로 확장했다.
- `tests/unit/eval/test_scheduler.py` (신규 3건): 누적 증거로 컷하는지, `finalists` 하한이 지켜지는지, "마지막 부분집합만 보면 이기는 후보"를 union이 올바로 이기는지. 구 구현으로 되돌리면 2건이 실제로 실패하는 것을 확인했다.

**남은 한계** — 60시드 중 Phase 2 5건·Phase 3 3건은 여전히 최고 후보를 놓친다. 그 시드들에서는 최고 후보가 측정된 항목에서 경쟁자와 **완전히 동일**하게 동작한다(예: Phase 3 seed=7은 49건 누적에서 6후보가 모두 0.8776). 이는 표본이 아니라 후보군 자체의 퇴화이므로, 스케줄러가 아니라 후보 다양성(변이 전략) 문제다. 45% 예산 안에서 어떤 컷 규칙으로도 분리할 수 없다.


### 3.9 bench-compare 리포트 · 파레토 SVG (2026-12-15)

`bench-compare`가 구조 대조 한 장에서 세 파일을 쓰도록 확장했다: `report.md`(베이스라인 vs 진화 최선 vs 파레토·지배 후보 + §8.3 대조), `pareto.svg`(stdlib만으로 그린 파레토 차트), `compare.json`. 베이스라인은 evolution이 run 시작 때 전체 split에서 측정해 `runs/{run_id}/artifacts/baselines.json`에 남기는 `seed:naive` 값이다.

```bash
uv run topoforge evolve --track a --generations 3 --run-id bc-a-fixture --out runs
uv run topoforge evolve --track b --generations 2 --provider-mode fixture --run-id bc-b-fixture --out runs
uv run topoforge bench-compare runs/bc-a-fixture runs/bc-b-fixture --report-dir bench/compare-fixture
uv run python scripts/verify_claims.py bench/compare-fixture/report.md     # OK
```

| 확인한 것 | 결과 | 근거 |
|---|---|---|
| `.md`·`.svg`·`.json` 실제 생성 | 세 파일 생성, SVG는 `xml.etree`로 파싱되고 모든 좌표가 캔버스 안 | `bench/compare-fixture/`·`bench/compare-sim/` (gitignored) |
| 파레토 · 베이스라인 · 지배 후보 구분 | §2에 `seed:naive` 행과 Δ, 차트에 사각형/원/다이아몬드/계단선 | `tests/unit/evolution/test_pareto_chart.py`·`test_compare_report.py` |
| `[T0]`/`[T2]` 구분 | `fixture`·`simulated`→`[T0]`, `replay`→`[T1]`, `real`→`[T2]`; §1은 두 run 모두 `real`일 때만 수치 | 단위 테스트 `test_report_promotes_real_numbers_to_the_summary` |
| 수치 주장 규칙 | `verify_claims.py` 통과 — 숫자 표에 `provider_mode`·`n_items`, §1에 비-real 수치 없음 | 위 재현 명령 |
| `n_items` 불일치 경고 | 베이스라인 180 vs 최선 80(ASHA 마지막 rung)일 때 Δ를 비교 불가로 표시 | `bench/compare-sim/report.md` §2 |

`[T2]`는 여전히 미검증이다: 두 run이 `real`일 때만 리포트 §1이 수치를 올리며, 그 실행은 아직 없다.

## 4. AC 상태

| AC | 기준 | 상태 | 근거 |
|---|---|---|---|
| AC-3.1 | Track A heldout 120건 pass_rate ≥ 0.95, p95 ≤ 20s, cost ≤ $0.03 **[T2]** | **미검증** | heldout 생성기 추가(`benchmarks/track_a/dataset.py`), `bench --track a --split heldout` 경로 동작. `fixture` 실행은 pass_rate 0.000 이라 의미 없음 → 실 키 필요 |
| AC-3.2 | Track B heldout 120건 p95 ≤ 3s, cost ≤ $0.002, cause macro-F1 ≥ 0.80 **[T2]** | **미검증** | 파이프라인은 계산한다(§3.3: macro-F1 0.933, p95 30.9 ms, $0.0016, `simulated`). 모델 실행이 아니므로 판정 불가 |
| AC-3.3 | R 제거 시 최종 fitness 하락, 5시드 CI 겹치지 않음 | **부분** | 하락은 재현(0.135), CI가 0.018 겹침 (§3.4) |
| AC-3.4 | Docker 이미지 빌드·크기 < 300 MB·healthcheck·`/v1/run` 200 | **미검증** | 이 환경에 Docker 데몬이 없다(`docker: not found`). `make docker-check`와 `Dockerfile.j2`(multi-stage·non-root·HEALTHCHECK)는 준비됨 |
| AC-3.5 | `emit_verified: true`가 gate 8단계 전부 pass일 때만 | **충족(T0)** | §3.2: 7 pass + 1 skip → false. `GateReport.emit_verified`는 전 단계 pass만 true |
| AC-3.6 | `verify_claims.py`가 모든 수치에 `provider_mode` 태그 확인, fixture 수치의 §1 등장 0건 | **충족(T0)** | §3.6 + 단위 테스트 5건 |
| AC-3.7 | 두 트랙 최종 구조 비교표 + 불일치 설명 | **부분** | `bench-compare`가 구조 대조 + 베이스라인/파레토/지배 후보를 `report.md`·`pareto.svg`·`compare.json`으로 생성(§3.9). Track B는 §8.3과 부분 일치, Track A는 fixture로 대조 불가(§3.5) |
| AC-3.8 | README의 모든 명령이 깨끗한 클론에서 동작 (`make quickstart`) | **부분** | `make`가 없는 환경이라 단계별로 직접 실행: `uv sync` → `validate` → `emit --no-gate` → `pytest tests/unit tests/integration`(전부 통과) → `bench --track b --split golden` 통과. `make` 자체는 미실행 |

## 5. SPEC과 다른 점

1. **R-3의 형태**: SPEC §5.4는 `verifier + 엔트리 loop-back`, `on_fail="repair"`, `max_loop_iterations=1`을 적는다. 이 IR에서 루프백 엣지는 엔트리의 문자열 입력으로 값을 되돌려야 하는데, verifier의 `ok`는 boolean이라 타입이 맞지 않는다(V-04). 그래서 **복구를 verifier 안에서 1회** 수행하고(`runtime/executor.py`의 `_repair_once`), 그래프 변경은 verifier 삽입(또는 기존 verifier의 `on_fail` 승격)까지다. 재시도 상한 1회는 같다.
2. **R-4의 컨텍스트 주입**: SPEC은 프롬프트의 `{retrieved}` 슬롯을 적지만 런타임은 시스템 프롬프트를 템플릿 렌더하지 않는다. 대신 `retrieved` 입력 포트를 추가하고 프롬프트에 한 문장을 덧붙인다(포트 이름이 곧 슬롯이다).
3. **R-1 길이 상한**: “길이 +20%”는 노드 프롬프트의 현재 길이에 대한 20%로 계산하되, **한 문장(180자) 이상은 허용**한다. 시드 프롬프트가 200자 남짓이라 순수 20%는 교정 문장 하나보다 작아 어떤 반성도 적용될 수 없다.
4. **S-5의 조건**: “라우터로 결정 가능한 조건이 데이터에 존재”를 **입력 길이**(≤6,000자 → 싼 경로)로 구현했다. 도메인 필드 이름을 가정하지 않기 위한 선택이고, `Condition(field="", op="matches", ...)`는 payload 전체를 대상으로 하는 결정적 술어다. tier는 medium 이상에서만 적용된다(한 단계 내려도 실제로 싸야 하므로).
5. **`provider_mode="simulated"` 추가**: AGENTS §6.1의 세 모드에 네 번째를 더했다. `fixture`는 스키마만 지키는 값을 내므로 Track B에서 순위 신호가 0이 되어 구조 실험 자체가 불가능하다. `simulated`는 라벨을 읽고 결함률을 모델링한 대역이며, `fixture`와 똑같이 성능 주장에 쓸 수 없다(`verify_claims.py`가 §1에서 막는다).
6. **아카이브 p95 비교**: SPEC §6.2의 교체 순서는 `… cost → p95 → genome_hash`다. p95는 측정값이고 in-process 실행에서 0.2 ms 수준의 잡음이 있어, 같은 cell·같은 fitness·같은 cost인 두 엘리트의 승자가 실행마다 바뀌면 AC-2.6(비트 동일)이 깨진다. `max(1 ms, 1%)` 이내 차이는 동률로 보고 genome_hash로 넘긴다(`archive/map_elites.py`의 `_same_p95`).
7. **Track A heldout 생성기 추가**: SPEC §8.1의 heldout 120건이 없어 AC-3.1을 잴 수 없었다. `HELDOUT_SEED=20261219`로 dev와 다른 문서 120건을 결정적으로 생성한다(골든 20건은 변경 없음 → N-13 해당 없음).
8. **Track B 러너북 인덱스**: SPEC §8.2는 “입력에 러너북 인덱스(12k 문서)”를 적는다. 12,000건을 프롬프트에 넣으면 3초/2k 토큰 예산이 불가능하므로, **`runbook_search` 툴**로 같은 정보에 접근하게 했다(툴 결과가 `retrieved` 포트로 들어간다).
9. **Track B 에미션**: `tool` 노드가 내장 툴이 아니면 emit preflight가 거부한다(`check_tool_support`). Track B 게놈은 in-process 벤치로 측정하고, 러너북 툴 구현을 동봉한 방출은 다음 단계다.
10. **ASHA의 rung 컷 근거와 `finalists` 하한**: SPEC §5.8은 rung 부분집합만으로 `top_k`를 고르는 의사코드와 "최종 후보 3개"를 적는다. 구현은 컷을 **그 후보가 이번 실행에서 평가받은 모든 항목(union)** 에 대한 fitness로 내리고, 비최종 rung에서 `finalists` 밑으로 자르지 않는다(§3.8). 근거는 두 가지다 — 버려진 앞 rung의 항목은 이미 지불한 증거이고, 18→6→2로 자르면 `finalists`가 도달 불가가 되어 SPEC이 규정한 3후보 CI 비교가 실행되지 않는다. 비용은 full sweep의 37.8%→43.3%로 AC-2.3의 45% 이내다.

## 6. 검증하지 못한 것

- **AC-3.1·AC-3.2 [T2]**: 실 제공자 호출 없음(`TF_ALLOW_REAL` 미설정, 예산 승인 없음). `[T2]` 수치를 이 문서 어디에도 성능으로 쓰지 않았다.
- **AC-3.4**: Docker 데몬 없음. 이미지 빌드는 커밋된 `Dockerfile.j2`와 `make docker-check`로만 준비됐다.
- **egress 프록시**: 샌드박스는 fixture/simulated만 넘긴다. real 제공자 호출의 네트워크 통제는 미구현.
- **real 모드 반성 변이**: 코드 경로(`evolution/reflection.py` → `MutationContext.reflection_hints`)는 있고 fixture 테스트로 힌트 우선순위를 검증했지만, 실제 모델이 쓴 교정 문장의 품질은 측정하지 않았다.
- **AC-3.3의 CI 분리**: 표본을 늘리거나 반복을 늘려 재측정해야 한다(현재 5시드·40문항·3세대).
- **AC-3.7의 Track A 쪽**: fixture 실행은 정확도 신호가 없어 구조 대조가 성립하지 않는다.
- **`make` 자체**: 이 환경에 없어 대상 정의만 검증했다(각 대상의 명령은 직접 실행).
- **CI 워크플로**: 이 저장소에는 `.github/workflows`가 없다. AC-3.6·AC-3.8의 “CI step/job”은 `make verify-claims`·`make quickstart`로만 존재하며, 자동 실행되는 CI는 없다.
- **ASHA의 잔여 오답**: 60시드 중 Phase 2 5건·Phase 3 3건은 여전히 최고 후보를 놓친다(§3.8). 그 시드들에서는 최고 후보가 측정된 항목에서 경쟁자와 완전히 동일하게 동작해 45% 예산 안의 어떤 컷 규칙으로도 분리할 수 없다 — 남은 문제는 스케줄러가 아니라 후보군 퇴화(변이 다양성)다.

## 7. 다음

1. `TF_ALLOW_REAL=1` + `TF_MAX_USD`로 Track A/B heldout 120건을 각 1회 측정 → AC-3.1·AC-3.2를 `[T2]`로 채운다.
2. Docker가 있는 환경에서 `make docker-check`.
3. AC-3.3 표본 확대(10시드·120문항)로 CI 분리 여부 재측정.
4. 러너북 툴을 동봉한 Track B 에미션(툴 레지스트리 방출) → Track B도 `emit_verified`까지.
5. Phase 3 후보군의 다양성 확보 — S-5/S-7을 거친 변이가 구조만 다르고 동작은 같은 후보를 대량으로 만든다(18후보 중 15후보가 3건 이내 차이). §3.8의 잔여 오답의 원인이다.
