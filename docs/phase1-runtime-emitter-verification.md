# Phase 1 — 런타임·Emitter·CLI 검증 기록

| 항목 | 값 |
|---|---|
| 실행일 | 2026-12-14 |
| 범위 | `ir/schema.py`, `runtime/**`, `emitter/**`, `benchmarks/track_a/**`, `cli.py`, `seeds/`, `tests/**`, `Makefile`, `.importlinter`, `scripts/check_no_graph_frameworks.py` |
| 실행 환경 | Python 3.12.16 · pydantic 2.14.4 · openai 3.68.0 · fastapi 0.168.0 · uvicorn 0.56.0 · typer 0.29.3 · jinja2 3.1.6 · httpx 0.29.0 · ruff 0.17.7 · mypy 2.4.1 · pytest 9.2.0 · import-linter 2.17 |
| 국면 | [T0] 구조 검증 (fixture). [T2] 실측은 게이트 8단계에서만 시도되며, 키가 없으면 `skip` |

## 1. 재현 명령 (이 5줄이 전부)

```bash
cd projects/topoforge
uv sync
uv run pytest                                        # 227 passed
uv run ruff check . && uv run ruff format --check .   # errors 0 / unchanged
uv run mypy --strict src                             # no issues (33 files)
uv run lint-imports && uv run python scripts/check_no_graph_frameworks.py src
```

방출 게이트까지:

```bash
uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a
# 실측(8단계)까지: TF_ALLOW_REAL=1 TF_API_KEY=... uv run topoforge emit ...
```

## 2. 실행 결과

### `uv run pytest`

```text
227 passed in 12.10s
```

| 파일 | 테스트 수 |
|---|---|
| `tests/unit/ir/test_types.py` | 27 |
| `tests/unit/ir/test_nodes.py` | 22 |
| `tests/unit/ir/test_validate.py` | 30 |
| `tests/unit/ir/test_genome.py` | 13 |
| `tests/unit/ir/test_schema.py` | 8 |
| `tests/unit/ir/test_schema_pydantic.py` | 14 |
| `tests/unit/ir/test_purity.py` | 3 |
| `tests/unit/runtime/test_executor.py` | 20 |
| `tests/unit/runtime/test_provider.py` | 13 |
| `tests/unit/runtime/test_server.py` | 9 |
| `tests/unit/runtime/test_validate.py` | 9 |
| `tests/unit/emitter/test_codegen.py` | 13 |
| `tests/unit/benchmarks/test_track_a_scoring.py` | 19 |
| `tests/unit/test_cli.py` | 9 |
| `tests/unit/test_seeds.py` | 5 |
| `tests/conformance/test_contract.py` | 9 |
| `tests/integration/test_vertical_slice.py` | 4 |
| **합계** | **227** |

### `uv run pytest --cov=topoforge.ir` (AC-1.1: ≥ 90%)

```text
Name                           Stmts   Miss Branch BrPart  Cover
----------------------------------------------------------------
src/topoforge/ir/__init__.py       7      0      0      0   100%
src/topoforge/ir/genome.py        37      0      0      0   100%
src/topoforge/ir/graph.py         25      0      0      0   100%
src/topoforge/ir/nodes.py        141      1     12      0    99%
src/topoforge/ir/schema.py       191     13     68      9    92%
src/topoforge/ir/types.py        118      4     74      4    96%
src/topoforge/ir/validate.py     150      3    106      2    98%
----------------------------------------------------------------
TOTAL                            669     21    260     15    96%
```

### 정적 검사

| 검사 | 명령 | 결과 |
|---|---|---|
| 린트 | `uv run ruff check .` | All checks passed (65 files) |
| 포맷 | `uv run ruff format --check .` | 65 files already formatted |
| 타입 | `uv run mypy --strict src` | Success: no issues found in 33 source files |
| 경계 | `uv run lint-imports` | 2 contracts kept (ir-is-pure, layers) |
| 프레임워크 금지 | `uv run python scripts/check_no_graph_frameworks.py src` | OK: no graph-framework imports |

### 방출 게이트 (seed:verified, track a)

`uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a`

| 단계 | 결과 | 증거 |
|---|---|---|
| 1. ruff | pass | `build/track_a/artifacts/gate/ruff.txt` |
| 2. ruff format | pass | `build/track_a/artifacts/gate/ruff-format.txt` |
| 3. mypy --strict | pass | `build/track_a/artifacts/gate/mypy-strict.txt` |
| 4. pytest (방출 코드 자체 테스트) | pass | `build/track_a/artifacts/gate/pytest.txt` |
| 5. 의존성 (`import main`, topoforge·langgraph 미사용) | pass | `build/track_a/artifacts/gate/dependencies.txt` |
| 6. 부팅 + `/healthz` | pass, **262–318 ms** (반복 실행 관측 범위, 기준 5,000 ms) | `build/track_a/artifacts/gate/boot.txt` |
| 7. `/v1/run` 3건 계약 | pass (200, output/trace/metrics, `x-trace-id`) | `build/track_a/artifacts/gate/contract.jsonl` |
| 8. `/v1/run` 5건 실측 | **skip** — `TF_ALLOW_REAL`/`TF_API_KEY` 없음 | `build/track_a/artifacts/gate/real_run.jsonl` |

`emit_verified: false` — 8단계가 skip이면 검증 완료를 주장하지 않는다(SPEC §7.6). CLI는 이때
종료 코드 **3**을 낸다(직접 확인). `code_hash = sha256:6d600ae9…0ee2e5`.

### CLI 종료 코드

| 명령 | 결과 |
|---|---|
| `topoforge validate seeds/track_a/seed_verified.json` | `no diagnostics — graph is valid`, exit 0 |
| `topoforge validate` (V-02 + V-12 위반 게놈) | 진단 출력, exit 1 |
| `topoforge emit … --no-gate` | 트리 생성, `emit_verified: false`, exit 0 |
| `topoforge emit …` (게이트) | 7 pass / 1 skip → exit 3 |
| `topoforge emit` (컴파일 실패 게놈) | exit 1 |
| `topoforge serve --service <미방출 디렉터리>` | exit 1 |

## 3. Phase 1 AC 대조

| AC | 상태 | 근거 |
|---|---|---|
| AC-1.1 pytest 전부 통과, `ir/` 커버리지 ≥ 90% | 충족 (208 passed, 96%) | §2 |
| AC-1.2 진단 코드별 통과 1 + 실패 1 (30개 이상) | 충족 (V-01~V-14, W-01, W-03 — `tests/unit/ir/test_validate.py` 30개) | §2 |
| AC-1.3 §4.9 23개 케이스 | 충족 | `tests/unit/ir/*` |
| AC-1.4 `validate`가 잘못된 게놈에 코드별 진단 + exit 1 | 충족 | `tests/unit/test_cli.py` |
| AC-1.5 방출 코드 ruff/mypy 오류 0, 그래프 프레임워크 미사용 | 충족 (게이트 1~3, 5) | §2 게이트 |
| AC-1.6 부팅 후 `/healthz` 200, `/v1/run` 3건 200, `x-trace-id` | 충족 (게이트 6~7, `tests/conformance`) | §2 |
| AC-1.7 동일 게놈 2회 방출 → `code_hash` 동일 | 충족 (`tests/unit/emitter/test_codegen.py`, integration) | §2 |
| AC-1.8 Track A 채점기 골든 20건 일치 | 충족 — 합성 골든 20건을 생성기로 만들고, 7개 단언별 손계산 기대값 표를 테스트로 고정 (`tests/unit/benchmarks/test_track_a_scoring.py`, 19개) | §2 |
| AC-1.9 [T2] `seed:verified` dev 20건 실측 | **미실행** — 실 제공자 키 없음. 게이트 8단계가 코드로 존재하고, `TF_ALLOW_REAL=1 TF_API_KEY=…`이면 5건 실측을 수행한다 | `emitter/gate.py::_real_run_check` |

AC-1.9(실측)가 비어 있으므로 **Phase 1 종료 선언은 하지 않는다.** 구현 슬라이스는 끝났고,
남은 항목은 실 제공자 1회 실행(20건)이다.

## 4. 구현 요약

- `ir/schema.py` — `TopoType` → pydantic 모델(`create_model`/`RootModel`) 및 **정적 소스 생성**
  (`render_pydantic_source`, `render_schema_module`). 별칭이 필요한 필드명·설명·open object·
  union·map·enum을 모두 처리하고, 사용된 이름만 import한다.
- `runtime/` — `spec`(6종 노드의 프레임워크 독립 표현), `executor`(asyncio, TaskGroup 병렬,
  게이트·스킵 전파, Tarjan SCC 기반 루프 재실행과 Cycle Guard, deadline/노드 타임아웃,
  토큰·비용·지연 스팬), `provider`(Protocol + 결정적 Fixture + Replay), `openai_compat`(D-1,
  `json_schema → json_object → none` 협상), `server`(FastAPI 팩토리, problem+json, 504/502/422,
  `/metrics`), `trace`/`cost`/`deadline`/`tools`/`validate`(닫힌 JSON Schema 부분집합 검증).
- `emitter/` — Jinja2 템플릿 + 결정적 문자열 조립으로 `service/**`(main·graph·nodes·schemas·
  genome·config·Dockerfile·Makefile·tests·runtime 복사본), `artifacts/**`(genome,
  emission_manifest), `EVAL_REPORT.md`를 생성. `emission_manifest.json`은 파일별 sha256과
  게이트 단계·증거 경로를 담고, `code_hash`는 `service/**`만 해시한다. 게이트는 8단계를
  서브프로세스로 실행하고 각 단계 로그를 `artifacts/gate/`에 남긴다.
- `benchmarks/track_a/` — SPEC §8.1 스키마(`LOAN_EXTRACTION`), 결정적 합성 생성기와 커밋된
  골든 20건, 필드 단위·F1·인용 검증을 수행하는 순수 채점기. 시드는 이 스키마를 그대로 쓴다.
- `cli.py` — `validate` / `emit` / `serve` / `version`, `--json`, 계약된 종료 코드.
- `seeds/track_a/seed_verified.json` — Track A 스키마를 쓰는 손으로 쓴 게놈(합성 데이터만, 시크릿·고객 데이터 없음).

## 5. SPEC과 다르게 구현한 점

1. **제공자 위치**: SPEC §3는 `eval/providers/{base,fixture,openai_compat}.py`를 두라고 하지만,
   이번 지시는 `runtime/provider.py`였다. 방출 서비스가 실행기에 제공자를 함께 복사해야 하므로
   `runtime/provider.py`(Protocol·Fixture·Replay) + `runtime/openai_compat.py`로 두었다. Phase 2의
   `eval/`은 이 모듈을 재사용하면 되고, 의존 방향(`eval → runtime`)과도 맞는다.
2. **방출 레이아웃**: SPEC §7.1의 `service/providers/` 대신 `service/runtime/provider*.py`로
   복사한다. 복사본이 실행기와 같은 패키지 안에 있어 상대 import가 유지된다(중복 사본 금지).
3. **`on_fail=repair|fallback` 미구현**: Phase 2 R-3(repair 루프)의 몫이라, 지금은 검증 실패 시
   `issues`에 `on_fail=… is not implemented in Phase 1`를 남기고 값을 그대로 통과시킨다.
   조용히 성공으로 계산하지 않는다.
4. **루프 의미**: `loop_back=True` 엣지는 소스 노드가 끝날 때 발화하고, `max_loop_iterations`로만
   상한을 둔다. SCC 내부 입력은 다음 패스에서 다시 파생되도록 초기화한다. Phase 2에서
   verifier 결과에 따른 조건부 loop-back으로 좁힌다.
5. **방출 `graph.py`의 형태**: SPEC §7.2의 `Executor(...).node(...).edge(...)` 예시처럼 배선을
   코드 리터럴로 고정하되, 실행 순서는 복사된 실행기가 위상적으로 결정한다(노드별 코드 전개는
   하지 않는다). 데이터 로딩 없음·프레임워크 없음·topoforge import 없음은 그대로 지킨다.
6. **JSON Schema 검증기**: `jsonschema` 의존성을 추가하지 않고, `TopoType`이 방출하는 닫힌
   부분집합(`type/enum/anyOf/items/properties/required/additionalProperties`)만 검증하는
   `runtime/validate.py`를 두었다(방출 코드 의존성 최소화, AGENTS §10.2의 새 의존성 회피).
7. **의존성 추가**: `fastapi·uvicorn·typer·jinja2·httpx`와 dev `import-linter`는 SPEC §3.3의
   기준값에 이미 있던 것이며, 이번에 실제로 사용해 `pyproject.toml`에 반영했다.
8. **`ir` 순수성 테스트의 허용 목록**: 손으로 적은 목록 대신 `sys.stdlib_module_names` +
   `pydantic`으로 바꿨다(N-5의 기계적 표현). I/O·환경 접근 금지 검사는 그대로다.
9. **게이트 8단계와 종료 코드**: 키가 없으면 8단계는 `skip`, `emit_verified=false`, CLI exit 3.
   "초록불이 실측 통과가 아니다"를 코드로 강제한 결과다.

## 6. 검증하지 못한 것 / 다음 단계

- **실 제공자 실측(AC-1.9)**: `TF_ALLOW_REAL=1` + `TF_API_KEY` + `TF_MAX_USD`로 5건(게이트) /
  20건(AC)을 돌려야 한다. 이 환경에는 키가 없다.
- **Track A dev 120 / heldout 120**: Phase 1은 합성 골든 20건만 커밋한다. dev/heldout 규모는
  Phase 2에서 생성기 파라미터를 늘려 만든다(`load_split`이 heldout을 기본 차단).
- **Docker 이미지 빌드**: Dockerfile은 생성되지만 이 환경에 Docker가 없어 빌드·크기(<300 MB)는
  확인하지 못했다(Phase 3 AC-3.4).
- **비용 계량의 실제 단가**: `runtime/cost.py`의 기본표는 방출·구조 검증용이며, Phase 2의
  `config/pricing.toml`이 `pricing_version`과 함께 대체한다.
