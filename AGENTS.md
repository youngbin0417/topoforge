# AGENTS.md — TopoForge 코딩 에이전트 지침

| 항목 | 값 |
|---|---|
| 대상 | 이 저장소에서 코드를 작성·수정하는 모든 AI 코딩 에이전트(사람 리뷰어 포함) |
| 짝 문서 | [`SPEC.md`](./SPEC.md) — 제품 계약 |
| 우선순위 | 이 문서와 `SPEC.md`가 충돌하면 **`SPEC.md`가 이긴다.** 단 §6(검증 원칙)만은 이 문서가 상위다 |
| 최종 갱신 | 2026-12-14 |

---

## 0. 이 문서의 지위

이 저장소의 코드는 두 종류의 독자를 가진다.

1. **사람**: 6개월 뒤의 나, 면접관, 이 코드를 이어받을 FDE.
2. **에이전트**: 지금 이 문서를 읽고 있는 너.

그래서 규칙은 "권장"이 아니라 **기계적으로 검사 가능한 형태**로 적는다. 검사할 수 없는 규칙은 여기 쓰지 않는다(그건 취향이다).

---

## 1. 프로젝트 한눈에

TopoForge는 고객사 평가셋 + SLA를 받아 에이전트 워크플로우 DAG를 진화 탐색하고, 최종 구조를 **프레임워크 의존성 없는 `asyncio` + `FastAPI` 코드**로 방출하는 메타 엔진이다.

너가 만드는 것은 5개 계층이다: **IR**(타입 있는 그래프) → **Mutator**(변이) → **Eval**(샌드박스·ASHA) → **Archive**(MAP-Elites) → **Emitter**(코드 생성). 여기에 **Benchmarks**(Track A/B)가 붙는다.

지금 상태를 확인하는 명령:

```bash
make status        # 이번 Phase의 남은 AC 목록과 마지막 실행 결과
make check         # ruff + mypy + pytest (fixture) — 커밋 전 필수
```

### 1.1 확정된 결정 (2026-12-14)

| # | 결정 | 이 저장소에서의 의미 |
|---|---|---|
| **D-1** | 모델 제공자 표준 인터페이스는 **`openai` Python SDK**. `base_url`/`api_key`로 OpenAI-compatible 엔드포인트(vLLM, Ollama 포함)를 교체 없이 붙인다 | 제공자 코드는 `eval/providers/openai_compat.py` 하나. 새 엔드포인트는 **설정으로만** 추가한다. Anthropic은 선택 어댑터이고 Phase 1 범위가 아니다 (SPEC §2.4, §14.1) |
| **D-2** | 저장소는 **공개(public)** | 커밋·픽스처·로그에 시크릿·내부 데이터·개인정보 금지. 아래 §2.1을 따른다 (SPEC §11, §14.1) |

이 두 줄을 바꾸는 일은 곧 계약 변경이다: `SPEC.md` §14.1과 이 표를 함께 고치고 PR 본문에 이유를 쓴다.

---

## 2. 절대 규칙 (Non-negotiables)

위반하면 리뷰에서 반려가 아니라 **CI가 막는다**. 예외는 사람이 이 문서를 고쳐서 만든다.

| # | 규칙 | 강제 수단 |
|---|---|---|
| N-1 | Python **3.12+**, 의존성은 **`uv`만**. `pip install`, `conda`, `poetry` 금지 | `uv.lock` 필수, CI는 `uv sync --frozen` |
| N-2 | `ruff check` 오류 0, `ruff format --check` 변경 0 | `make lint` |
| N-3 | `mypy --strict` 오류 0 (`src/` 전체) | `make typecheck` |
| N-4 | `src/topoforge`와 방출 코드 어디에도 `langgraph`, `langchain`, `autogen`, `crewai`, `dspy` import 금지 | `scripts/check_no_graph_frameworks.py` (CI) |
| N-5 | `ir/`는 stdlib + pydantic만 import. I/O·난수·환경·시간·네트워크 금지 | `import-linter` 계약 + `tests/unit/ir/test_purity.py` |
| N-6 | `eval/`은 게놈을 수정하지 않는다. 실행·채점·집계만 | 코드 리뷰 + 타입(`FrozenModel` 입력) |
| N-7 | **모의 성공은 통과가 아니다** (§6) | `provider_mode` 태그, `verify_claims.py` |
| N-8 | 새 검증 규칙은 통과 1 + 실패 1 테스트 없이는 머지 불가 | `tests/unit/ir/test_validate_*.py` |
| N-9 | 시크릿·개인정보·실제 고객 데이터를 코드·테스트·픽스처·로그·커밋 이력에 넣지 않는다 (§2.1, D-2) | `pre-commit` 시크릿 스캔, `git grep` 리뷰, 픽스처 합성 원칙 |
| N-10 | 실 제공자 호출은 `pytest -m real` + `TF_ALLOW_REAL=1` + `TF_MAX_USD` 없이는 불가 | `tests/real/conftest.py`가 환경 확인 |
| N-11 | PR 하나 = 관심사 하나. 변경 ≤ 400줄(테스트·픽스처·생성물 제외) | PR 템플릿 체크박스 |
| N-12 | 테스트는 결정적이다. 시드 없는 난수, 벽시계 의존, 네트워크 없음 | `pytest-randomly` 비활성 + 리뷰 |
| N-13 | `benchmarks/*/data/golden/**` 변경은 PR 본문에 라벨 변경 사유 필수 | `scripts/check_golden_diff.py` |
| N-14 | `# type: ignore`는 코드와 사유 주석 없이는 금지 (`# type: ignore[union-attr]  # reason: ...`) | `ruff` PGH003 + 리뷰 |
| N-15 | 방출 코드는 `topoforge`를 import하지 않는다 | emit gate 5단계 |

### 2.1 공개 저장소 가드레일 (D-2)

이 레포의 커밋 이력은 누구나 읽는다. 아래는 취향이 아니라 **커밋 전 체크**다.

1. **시크릿은 `.env`에만.** `.env.example`에는 키 **이름**만 쓴다. 코드·테스트·문서·`manifest.json`·에러 메시지에 키 값을 쓰지 않는다.
2. **픽스처는 합성 또는 비식별만.** 실제 고객 문서·메일·로그 원본을 `benchmarks/`·`tests/`에 넣지 않는다. 비식별이 필요하면 치환표를 저장하지 않는다(원복 불필요).
3. **`runs/`, `build/`는 커밋 금지.** `.gitignore`에 있고, 프롬프트·문서 본문·요청 헤더가 이력에 남는 경로가 여기다.
4. **로그·예외 메시지에 프롬프트·문서 본문 금지.** `item_id`·해시만 남긴다.
5. **키가 새면 회전한다.** 이력 재작성은 이미 공개된 것을 되돌리지 못한다.
6. **로컬/사내 엔드포인트 주소는 호스트까지만.** 경로·토큰·포트는 마스킹한다 (D-1).
7. **공개 데이터 라이선스 확인.** 공개 레포에는 재배포 가능한 데이터만. 의심스러우면 로컬에 두고 집계 수치만 커밋한다 (SPEC §14.2 Q4).

---

## 3. 툴체인과 명령

### 3.1 설치

```bash
uv sync                 # 개발 의존성 포함
uv run pre-commit install
```

### 3.2 일상 명령

| 명령 | 용도 |
|---|---|
| `make check` | lint + typecheck + unit (커밋 전 3초~30초) |
| `make test` | 전체 fixture 테스트 |
| `make test-real` | 실 제공자 테스트 (비용 발생, `TF_MAX_USD=1`) |
| `make evolve` | Track A 진화 1회 (기본 5세대) |
| `make emit` | 방출 + gate |
| `make bench` | heldout 실측 |
| `make status` | Phase 진척 / 남은 AC |
| `make clean` | `runs/`, `build/`, 캐시 삭제 (**데이터셋은 건드리지 않는다**) |

### 3.3 `pyproject.toml` 기준값

```toml
[project]
name = "topoforge"
requires-python = ">=3.12"
dependencies = [
  "pydantic>=2.9",
  "pydantic-settings>=2.4",
  "openai>=1.40",          # D-1: 표준 제공자 SDK. base_url로 OpenAI-compatible 엔드포인트까지 커버
  "httpx>=0.27",
  "fastapi>=0.115",
  "uvicorn>=0.30",
  "typer>=0.12",
  "jinja2>=3.1",
]

[dependency-groups]
dev = ["pytest>=8", "pytest-asyncio>=0.24", "pytest-cov>=5", "ruff>=0.6",
       "mypy>=1.11", "import-linter>=2.0", "pre-commit>=3.8"]

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.ruff.lint]
select = ["E", "F", "W", "I", "UP", "B", "SIM", "RET", "PTH", "ASYNC", "PGH", "RUF"]
# ASYNC: async 함수 안의 블로킹 호출 금지. 이 프로젝트에서 특히 중요하다.

[tool.mypy]
python_version = "3.12"
strict = true
warn_unreachable = true
disallow_any_generics = true
plugins = ["pydantic.mypy"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
markers = [
  "real: 실제 제공자 호출 (TF_ALLOW_REAL=1 필요)",
  "slow: 10초 이상",
  "sandbox: subprocess 실행 포함",
]
addopts = "-q --strict-markers"
```

> `ASYNC` 룰은 장식이 아니다. Track B의 3초 예산은 `time.sleep`, 동기 `httpx.get`, 블로킹 파일 읽기 하나로 날아간다.

---

## 4. 모듈 경계

### 4.1 의존 방향

```text
cli ──► {mutator, eval, archive, emitter}
mutator ──► ir
eval    ──► ir, runtime
archive ──► ir, eval.metrics(타입만)
emitter ──► ir, runtime(template 원본)
runtime ──► ir(타입만)
ir      ──► stdlib, pydantic
```

`import-linter` 계약(`.importlinter`):

```ini
[importlinter]
root_packages = topoforge

[importlinter:contract:ir-is-pure]
name = IR must not depend on anything but pydantic
type = forbidden
source_modules = topoforge.ir
forbidden_modules = topoforge.mutator, topoforge.eval, topoforge.archive, topoforge.emitter, httpx, fastapi, jinja2

[importlinter:contract:layers]
name = layered architecture
type = layers
layers =
    topoforge.cli
    topoforge.emitter
    topoforge.archive
    topoforge.mutator
    topoforge.eval
    topoforge.runtime
    topoforge.ir
```

`emitter`가 `eval`을 import하면 "방출 코드가 평가기 없이도 돈다"는 보장이 깨진다. 계약 위반은 빌드 실패다.

### 4.2 모듈별 책임과 금지

| 모듈 | 하는 일 | **하지 않는 일** |
|---|---|---|
| `ir/` | 타입 격자, 노드·그래프·게놈 모델, 정적 검증 | 파일·네트워크·환경·시간·난수·로깅, "편의상" 상위 모듈 참조 |
| `mutator/` | 게놈 → 게놈. 변이·교차·선택 | 평가, 실행, 파일 쓰기, 제공자 호출 |
| `eval/` | 데이터 로딩, 샌드박스 실행, 채점, 지표, ASHA | 게놈 수정, 코드 생성, 리포트 작성(→ emitter가 한다) |
| `archive/` | 엘리트 배치·교체, 파레토 | 평가 재실행 |
| `emitter/` | 코드 트리 생성, gate 실행 | 탐색, 채점 로직 재구현(채점기는 벤치마크 것 재사용) |
| `runtime/` | 실행기·트레이스·비용·FastAPI 팩토리 | 게놈·IR 생성, 설정 로딩(설정은 `config.py`) |
| `benchmarks/` | 트랙별 스키마·데이터·채점기·리포트 | IR 변경, 공통 유틸 중복 구현(→ `benchmarks/common/`) |

### 4.3 IR 순수성 — 실무적으로 무슨 뜻인가

```python
# ❌ 금지: ir/validate.py가 환경을 읽는다
if os.environ.get("TF_STRICT"):
    ...

# ❌ 금지: ir/genome.py가 시간을 박는다
lineage = Lineage(created_at=datetime.now())


# ✅ 올바름: 필요한 값은 인자로 받는다
def validate_graph(graph: Graph, *, tools: ToolRegistry | None = None) -> list[Diagnostic]: ...
```

이유: IR은 캐시 키이자 재현성의 뿌리다. 같은 게놈이 실행마다 다른 해시를 내면 아카이브·중복제거·재현이 전부 무너진다.

---

## 5. 코드 규칙

### 5.1 타입

- 공개 함수·메서드: 파라미터와 반환 모두 주석. `Any`는 경계(제공자 응답 파싱)에서만, 즉시 좁힌다.
- 모델은 pydantic v2. IR·설정·아티팩트는 `ConfigDict(frozen=True, extra="forbid")`.
- `dict[str, object]` 같은 뭉뚱그린 타입 금지. 포트·메트릭은 명시 모델로.
- `Optional[X]` 대신 `X | None`.

### 5.2 async

- I/O는 전부 `async`. 라이브러리가 동기면 `asyncio.to_thread`로 감싼다.
- 병렬은 `asyncio.TaskGroup`. `gather(return_exceptions=True)`로 예외를 삼키지 않는다.
- 모든 외부 호출에 타임아웃. `httpx.Timeout(connect=2.0, read=..., write=..., pool=1.0)`.
- 취소(`CancelledError`)를 잡아서 로그만 남기고 계속하지 않는다. 재발생시킨다.

### 5.3 예외

- `except Exception: pass` 금지. `except Exception`은 경계(항목 단위 평가)에서만, 그리고 반드시 기록.
- 도메인 예외는 `errors.py`에: `TopoForgeError` → `CompileError`, `EvalError`, `EmitError`, `BudgetExceeded`, `DeadlineExceeded`.
- 사용자 입력 오류는 `Diagnostic`으로 돌려준다(예외 아님). 예외는 "우리 잘못"에만.

### 5.4 로깅

- 구조화 JSON lines. 필드: `ts, level, run_id, genome_id, item_id, node, event, latency_ms, cost_usd`.
- `print()` 금지(CLI 사용자 출력만 예외, 그리고 그건 `typer.echo`).
- 프롬프트 전문은 DEBUG에서만, 그것도 `TF_LOG_PROMPTS=1`일 때만.

### 5.5 이름

- 노드 id·포트 이름: `^[a-z][a-z0-9_]{0,63}$` (IR이 강제).
- 변이 이름: `"S-1.insert_verifier"`, `"R-2.schema_repair"`, `"C-1.subtree_swap"`.
- 테스트 이름: `test_{대상}_{조건}_{기대}`. 예: `test_validate_unknown_port_reports_v02`.

---

## 6. 검증 원칙 — 모의 성공은 통과가 아니다

이 프로젝트의 제품 가치는 "실측했다"는 주장에 있다. 그 주장을 스스로 훼손하지 않기 위한 규칙이다.

### 6.1 증거 3계층

| 계층 | 이름 | 무엇을 검증하나 | 어디서 | 리포트 표기 |
|---|---|---|---|---|
| **T0** | 구조 검증 | 타입·배선·코드 생성·실행 순서·에러 경로 | unit/integration, `fixture` | `[fixture]` |
| **T1** | 리플레이 | 과거 실 응답에 대한 회귀 | `replay` 픽스처 | `[replay]` |
| **T2** | 실측 | 실제 제공자·실제 데이터에서의 정확도·지연·비용 | `pytest -m real`, `bench` | `[실측]` |

**규칙**

- T0만으로 "동작한다"고 말할 수 있는 것은 **구조**까지다. "정확도 92%"는 T0에서 절대 말하지 않는다.
- `SPEC.md`에서 `[T2]`로 표시된 AC는 **T2 증거 없이 완료 처리 불가**다.
- 모든 수치에는 `provider_mode`와 `n_items`가 붙는다. 둘 없는 숫자는 리포트에 못 들어간다.
- `synthetic` fixture의 `pass_rate`는 **보고 금지**. 스키마만 지키면 통과하는 항목이 섞여 있어 숫자가 의미 없다.
- `replay`에서 `p95`를 계산하지 않는다. 재생은 지연을 재현하지 못한다.

### 6.2 "완료"의 정의 (Definition of Done)

작업 하나를 끝냈다고 말하려면 **9개 전부**:

1. 코드가 `make check`를 통과한다 (ruff, mypy --strict, unit).
2. 새 동작에 테스트가 있다. 버그 수정이면 **버그를 재현하는 테스트**가 먼저 있다.
3. 해당 계층의 증거가 파일로 남아 있다 (경로를 말할 수 있다).
4. `[T2]` 항목이면 `provider_mode="real"` 아티팩트가 있다.
5. 실패 경로를 한 번은 실제로 돌려 봤다 (타임아웃, 스키마 위반, 제공자 429 중 최소 1개).
6. 로그·리포트에 비밀·개인정보가 없다.
7. `SPEC.md`와 다르게 구현했다면 그 차이와 이유를 PR 본문에 적었다.
8. 재현 명령 1줄로 같은 결과가 나온다.
9. 남은 일(있다면)을 이슈로 만들었다.

### 6.3 실패를 성공으로 계산하지 않는 구체 규칙

| 상황 | ❌ 잘못된 처리 | ✅ 올바른 처리 |
|---|---|---|
| 샌드박스가 죽음 | 그 항목 제외하고 pass_rate 계산 | `status="sandbox_error"`로 **실패** 계산, `failure_class="harness_error"` |
| 제공자 429 | 재시도 후 조용히 넘어감 | 재시도(백오프) 후에도 실패면 실패 항목. `retry_count` 기록 |
| 스키마 위반 후 repair 성공 | 통과로 계산 | `schema_violation_rate`에 **계상**. 통과는 통과로 두되 위반 이력은 남긴다 |
| fixture에서 통과 | "동작 확인" | "구조 확인"으로만 표현. 성능 수치 없음 |
| 타임아웃 | 부분 결과를 200으로 반환 | 504 + `deadline-exceeded`. 부분 결과는 트레이스에만 |
| 예산 초과로 중단 | 결과 폐기 | `budget_truncated: true`로 유효하게 보고, "불완전 탐색" 명시 |
| 평가 항목 일부만 실행 | 남은 것으로 평균 | `n_items`를 실제 실행 수로 기록. 계획 수와 다르면 명시 |

### 6.4 실 제공자 테스트 규약

```python
# tests/real/conftest.py (개념)
import os
import pytest


@pytest.fixture(scope="session", autouse=True)
def _guard() -> None:
    if os.environ.get("TF_ALLOW_REAL") != "1":
        pytest.skip("real provider tests need TF_ALLOW_REAL=1")
    if "TF_MAX_USD" not in os.environ:
        pytest.fail("set TF_MAX_USD to cap spend")
```

- 실 테스트는 `n ≤ 20` 항목, 비용 상한 필수.
- 로컬/소버린 엔드포인트도 같은 규약을 쓴다: `TF_BASE_URL`만 바꾸고 같은 `openai_compat` 어댑터로 돈다. 로컬이라도 토큰·지연은 계상하고, 결과는 `provider_mode="real"`로 기록한다(D-1).
- 실행 결과는 `runs/real/{timestamp}/`에 남기고 **커밋하지 않는다**.
- 야간/수동 실행. PR CI는 T0만 돈다. **PR CI 초록불은 "실측 통과"가 아니다.** 이 문장을 PR 템플릿에 넣는다.

---

## 7. 작업 단위와 PR

### 7.1 브랜치·커밋

```text
feat/ir-router-node
fix/v13-entry-loop-false-positive
test/asha-budget-ablation
docs/spec-track-b-latency-budget
refactor/eval-provider-protocol
```

커밋은 Conventional Commits. 본문에 **무엇을 왜** 한 줄.

```text
feat(ir): add RouterNode with deterministic branch gating

Ports are `value`/`route`; gates are validated against branch ids (V-07).
Router never calls an LLM, so Track B's 3s budget stays intact.
```

### 7.2 PR 크기와 분할

- 한 PR = 한 관심사. 400줄 초과면 쪼갠다.
- 다음은 **절대 한 PR에 섞지 않는다**: IR 스키마 변경 + 변이 추가 / 리팩터 + 동작 변경 / 벤치마크 데이터 + 코드.
- 큰 기능은 "계약 PR → 구현 PR → 실측 PR"로 나눈다. 계약 PR은 테스트(실패하는)와 타입만 담는다.

### 7.3 PR 템플릿 (그대로 사용)

```markdown
## 무엇을
(한 문단)

## 왜
연결된 SPEC 절: §X.Y / AC-X.Y

## 검증
- [ ] `make check` 통과
- [ ] 새/수정 테스트: (파일 경로)
- [ ] 증거 경로: (예: runs/2026-12-14T21-00-00_a_seed7/report.md §2)
- [ ] `[T2]` 항목이면 `provider_mode="real"` 아티팩트: (경로)
- [ ] 실패 경로 1개 실제 실행: (어떤 것)
- [ ] PR CI 초록불은 실측 통과가 아님을 확인

## SPEC과 다른 점
(없으면 "없음". 있으면 이유와 SPEC 수정 필요 여부)

## 남은 일
(이슈 링크)
```

### 7.4 리뷰 체크리스트 (리뷰어가 보는 순서)

1. **경계**: 이 코드가 있어야 할 모듈에 있는가? `ir/`에 I/O가 들어오지 않았나?
2. **타입**: `Any`가 경계를 넘어 흘러다니지 않나?
3. **실패 경로**: 예외가 삼켜지지 않았나? 실패가 성공으로 계산되지 않나?
4. **결정성**: 시드·시간·네트워크 의존이 테스트에 없나?
5. **비용**: 새 LLM 호출이 예산 가드 안에 있나?
6. **문서**: `SPEC.md`와 어긋나지 않나? 어긋나면 어느 쪽을 고쳐야 하나?
7. **크기**: 쪼갤 수 있나?

---

## 8. 안티패턴 (보면 반려)

| 안티패턴 | 왜 나쁜가 | 대신 |
|---|---|---|
| `try: ... except Exception: pass` | 실패를 숨긴다. 평가에서는 거짓 성공이 된다 | 경계에서 잡고 `Diagnostic`/`failure_class`로 기록 |
| 변이 안에서 `validate_graph` 생략 | 깨진 게놈이 평가로 흘러가 샌드박스가 죽는다 | 변이 후 항상 검증, 실패 시 `None` |
| `eval/`에서 게놈 `model_copy(update=...)` | 평가가 탐색 상태를 오염시킨다 | 평가는 읽기 전용. 변경은 mutator에서만 |
| 테스트에서 실 제공자 호출 | 비용·비결정성·CI 불안정 | fixture + `-m real` 분리 |
| `pass_rate`를 fixture에서 리포트에 기입 | 제품 주장의 근거가 사라진다 | §6.1 |
| 방출 템플릿에 `from topoforge import ...` | 납품물이 엔진에 종속 | `runtime/` 복사 |
| 예외 메시지에 프롬프트·문서 본문 포함 | 고객 데이터 유출 | `item_id`, 해시만 |
| `time.time()`으로 지연 측정 | 벽시계 점프에 취약 | `time.perf_counter()` |
| 노드 실행 순서를 dict 순서에 의존 | 재현 불가 | 명시적 위상 정렬, 생성 코드에 하드코딩 |
| `float` 금액 비교 `==` | 부동소수 오차 | 상대오차 `1e-6` |
| 아카이브 키를 float 튜플로 | 부동소수 키 충돌 | 정수 bin index |

---

## 9. 자주 하는 작업 레시피

### 9.1 새 노드 타입 추가 (예: `CacheNode`)

1. `SPEC.md` §4.3 표에 행을 추가하고 포트를 정의한다 (**문서 먼저**).
2. `ir/nodes.py`에 `class CacheNode(NodeBase)` + `kind: Literal["cache"]`. `outputs` 프로퍼티 구현.
3. `AnyNode` union에 추가.
4. `ir/validate.py`에 필요한 규칙 추가(예: 캐시 키 포트 필수) → `V-15`.
5. 테스트: 모델 생성·직렬화·검증(통과 1, 실패 1).
6. `runtime/executor.py`에 실행 의미 구현 + 타임아웃 준수.
7. `emitter/codegen.py` + 템플릿에 생성 규칙 추가, conformance 테스트 1개.
8. `SPEC.md` §4.9 표에 케이스 추가.

### 9.2 새 변이 연산 추가 (예: `S-8.loop_until_ok`)

1. `mutator/base.py`의 `Mutation` Protocol 구현. `name`은 `S-8.loop_until_ok`.
2. **`None` 반환 규약**: 전제 불충족이면 `None`. 예외 던지지 않는다.
3. `fuzz` 테스트에 자동 포함되는지 확인(`tests/integration/test_mutation_fuzz.py`가 registry를 순회).
4. 불변식: 결과가 `validate_graph` 통과 또는 진단. `max_nodes`, `max_prompt_growth` 준수.
5. `lineage.operators`에 이름과 파라미터 기록.
6. `SPEC.md` §5.3 표에 추가 (전제·변환·기대효과·비용).
7. ablation 스크립트에 등록(효과를 주장하려면 ablation이 있어야 한다).

### 9.3 새 검증 규칙 추가

1. 코드 번호를 `SPEC.md` 부록 B에 예약한다 (다음 번호 사용, 재사용 금지).
2. `validate.py`에 구현. 메시지에 **해결 방법**을 포함한다.
3. 통과 케이스 1 + 실패 케이스 1 (`tests/unit/ir/test_validate_{code}.py`).
4. 기존 시드 4개가 여전히 통과하는지 확인 (`make seeds-check`).
5. 심각도 결정: 잘못된 결과가 **확실히** 나면 error, 가능성만 있으면 warning. warning은 리포트에 집계된다.

### 9.4 새 벤치마크 트랙 추가

1. `benchmarks/common/protocol.py`의 `BenchTrack` 구현: `schema -> TopoType`, `load(split) -> Dataset`, `score(item, output) -> ItemScore`.
2. `heldout` 로더는 `bench` CLI에서만 호출 가능하게 분리.
3. 채점기는 순수 함수. LLM 호출 금지.
4. 골든 20건에 대한 손계산 기대값 테스트.
5. 지연 예산 표를 `SPEC.md` §8에 추가 (단계별 ms).
6. SLA 4개를 `config/budgets.toml`에 추가, Phase AC에 `[T2]` 기준 추가.

### 9.5 IR 스키마 변경 (`schema_version` 올리기)

1. 왜 필요한지 이슈에 적는다. **대부분의 경우 필요 없다** — 필드 추가는 기본값으로 해결된다.
2. `schema_version`을 올리고 `ir/migrations/v1_to_v2.py` 작성(양방향 또는 단방향 명시).
3. 기존 `runs/*/best.genome.json`이 로드되는지 테스트(`tests/unit/ir/test_migrations.py`).
4. 아카이브·캐시 키가 바뀌므로 이전 실행과 비교 불가임을 리포트에 명시.
5. `SPEC.md` §4.5 해시 규칙 절 갱신.

### 9.6 새 모델 · 새 엔드포인트 추가 (D-1)

새 제공자를 붙이는 일은 **대부분 설정 변경**이다. 코드를 고치기 전에 이 순서를 따른다.

1. OpenAI-compatible 엔드포인트인가? → `config/models.toml`에 모델 id·컨텍스트 한도, `config/pricing.toml`에 단가(`$0` 가능)를 추가하고 끝낸다. 코드 변경 없음.
2. structured output 지원 여부를 적는다(`json_schema` / `json_object` / 없음). 엔드포인트가 `json_object`만 받으면 `openai_compat`이 클라이언트 검증으로 내려가고, 판정은 `verifier`가 한다(SPEC §2.4).
3. 새 SDK가 필요한가(예: Anthropic)? → `uv add` 전에 **먼저 묻는다**(§10.2). 같은 `Provider` Protocol을 구현하고, 계약 테스트(`test_provider_contract`)를 통과해야 머지된다.
4. 키는 `.env`에만. `manifest.json`에는 `api_key_present`와 `base_url` 호스트만 남긴다(§2.1).
5. 실측은 `TF_ALLOW_REAL=1` + `TF_MAX_USD`로 1건 이상. 로컬 엔드포인트라도 토큰·지연은 기록한다.

---

## 10. 에이전트 행동 규칙

### 10.1 작업 순서 (건너뛰지 않는다)

```text
1. 탐색  — 관련 파일·SPEC 절·기존 테스트를 읽는다. 추측으로 시작하지 않는다.
2. 계획  — docs/plan/{issue}.md 에 5줄: 목표 / 건드릴 파일 / 테스트 / 검증 명령 / 위험.
3. 계약  — 타입·인터페이스·실패 케이스를 먼저 쓰고, (가능하면) 실패하는 테스트를 만든다.
4. 구현  — 작게. 한 번에 한 계층.
5. 검증  — make check → 해당 계층 테스트 → (필요시) 실측 1건. 결과를 파일로 남긴다.
6. 보고  — §11 템플릿.
```

### 10.2 멈춰야 하는 순간

다음을 발견하면 **진행하지 말고 멈춰서 묻는다.**

- `SPEC.md`가 두 가지로 읽히고, 선택에 따라 데이터 스키마나 SLA가 달라진다.
- 새 의존성이 필요하다 (`uv add` 전에 승인).
- 제공자·모델·가격을 정해야 한다 (D-1은 끝났지만 예산 상한은 미정: SPEC §14.2 Q2). 새 SDK나 새 공급자가 필요해지면 그것도 여기서 멈춘다.
- 벤치마크 라벨을 바꿔야 한다 (N-13).
- 실측 비용이 `TF_MAX_USD`를 넘을 것 같다.
- 재현되지 않는 결과를 발견했다 (테스트를 통과시키려고 기준을 낮추지 않는다).

멈출 때는 **무엇이 막혔는지, 지금까지 확인한 것, 선택지 2개와 추천**을 함께 적는다. "안 됩니다"만 쓰지 않는다.

### 10.3 하면 안 되는 것

- 테스트를 통과시키려고 assertion을 약하게 만들기 (`assert x >= 0`으로 바꾸기).
- `[T2]` 항목을 fixture 결과로 완료 표시하기.
- 실패한 실측을 "환경 문제"로 규정하고 넘어가기 (재현 로그를 남기고 보고한다).
- `runs/`, `build/`를 커밋하기.
- `SPEC.md`를 조용히 고치기 (고칠 때는 PR 본문에 "계약 변경" 절을 만든다).
- 생성 코드를 손으로 고쳐 gate를 통과시키기 (템플릿을 고친다).

### 10.4 시간·범위 감각

- "일단 돌아가게"와 "맞게"는 다르다. 이 프로젝트는 **맞게**가 제품이다.
- Phase를 건너뛰지 않는다. Phase 1의 emit gate가 없으면 Phase 2의 숫자는 검증 불가다.
- 막힌 곳에서 30분 이상 같은 방법을 반복하지 않는다. 다른 경로를 찾거나 §10.2로 멈춘다.

---

## 11. 완료 보고 템플릿

```markdown
### 완료: {작업 이름}

**결과**: (한 문장. 무엇이 이제 가능해졌나)

**증거**
| 항목 | 값 | 계층 | 경로 |
|---|---|---|---|
| pass_rate (Track A dev, n=20) | 0.90 | T2 | runs/…/artifacts/metrics.json |
| 방출 gate | 8/8 pass | T0+T2 | build/track_a/artifacts/emission_manifest.json |

**검증한 것**
- (명령 + 결과 요약)

**검증하지 못한 것 / 가정**
- (예: Track B p95는 아직 측정 안 함 — Phase 3)

**SPEC과 다른 점**
- 없음 / (내용 + SPEC 수정 필요 여부)

**다음**
- (한 줄)
```

이 템플릿에 빈칸이 남아 있으면 작업은 끝난 것이 아니다.

---

## 12. 참고: 이 저장소에서 자주 틀리는 것

1. **포트 이름 혼동**: `llm`의 출력은 `text`(문자열)와 `data`(스키마) 둘 다다. `verifier`에 넣을 것은 `data`다.
2. **`verifier.inputs.in`은 `any`로 열어 둔다** (§SPEC §4.7 노트). 닫으면 V-05가 정상 그래프를 막는다.
3. **엔트리 노드의 입력은 요청 스키마**다. 진입 엣지가 없어도 정상.
4. **루프는 엔트리로 되돌린다.** 중간 노드로 되돌리면 V-13(다중 작성자)에 걸린다.
5. **`p95`는 nearest-rank**, 보간 없음. 워밍업 제외.
6. **비용은 항목 평균**이다. 총액이 필요하면 `n_items`를 곱한다(리포트에서 명시).
7. **아카이브 키는 정수 bin index**, float 아님.
8. **`content_hash`는 lineage 제외**. 계보가 다르면 같은 구조라도 별개 개체다(중복 제거는 hash, 계보 추적은 별도).
9. **fixture에서 `p95`를 재지 않는다.** replay도 마찬가지.
10. **`asyncio.TaskGroup`은 첫 예외에서 형제를 취소한다.** 팬아웃에서 부분 실패를 허용하려면 `JoinNode.mode="first_ok"` 의미를 구현할 때 개별 태스크에서 예외를 잡아 결과로 바꾼다(그리고 실패를 `agreement`에 반영).
