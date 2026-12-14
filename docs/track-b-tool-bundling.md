# Track B 툴 동봉 에미션 — 검증 기록

| 항목 | 값 |
|---|---|
| 실행일 | 2026-12-14 |
| 범위 | `emitter/toolbundle.py`·`emitter/templates/tools/runbook_search.py.j2`(신규), `emitter/{codegen,emitter,gate}.py`, `emitter/templates/main.py.j2`, `runtime/server.py`, `tests/unit/emitter/test_toolbundle.py`·`tests/integration/test_track_b_emit.py`(신규), `SPEC.md` §7.1 |
| 실행 환경 | Python 3.12 · ruff · mypy --strict · pytest · import-linter 2.17 · Docker **없음** |
| 국면 | **[T0] 구조 검증** — 이 문서의 수치는 `fixture` 라벨이며 정확도·지연·비용 주장이 아니다 (AGENTS §6.1) |

## 1. 재현 명령

```bash
cd projects/topoforge
uv run pytest                                          # 396 passed in 50.1s
uv run ruff check . && uv run ruff format --check .    # errors 0 / 136 files unchanged
uv run mypy --strict src                               # no issues (67 files)
uv run lint-imports                                    # 4 contracts kept
uv run python scripts/check_no_graph_frameworks.py src # OK

# Track B 시드(seed:search) 방출 + 8단계 게이트
uv run python -c "from topoforge.seeds import seed_b_search as s; \
from topoforge.emitter import emit; emit(s(), 'build/track_b', track='b')"
```

`make` 바이너리가 없는 환경이라 위 명령을 직접 실행했다. `build/`는 `.gitignore` 대상이므로
증거 파일은 실행 후 그 자리에서 확인한다.

## 2. 무엇이 바뀌었나

| 모듈 | 책임 |
|---|---|
| `emitter/toolbundle.py` | 게놈이 이름으로 부르는 툴을 `BundledTool`(코드·데이터·시그니처)로 해석. `runbook_search`는 `benchmarks.track_b.runbooks.build_corpus()`에서 12,000건을 받아 gzip(156KB, `mtime=0`)으로 동봉하고, BM25 검색기 소스를 렌더링. `missing_tool_names`·`tool_signatures`로 V-09·E-EMIT-01이 같은 표를 본다 |
| `emitter/templates/tools/runbook_search.py.j2` | 방출용 BM25 검색기(k1=1.2, b=0.75, 동점은 `runbook_id` 순). stdlib만 쓰고 모듈 import 시 인덱스를 한 번 만든다 |
| `emitter/codegen.py` | `GeneratedTree`에 `data`(바이너리 자산)·`bundles` 추가. 툴을 쓰는 게놈만 `service/tools/**`·`service/tests/test_tools.py`를 얻는다 |
| `emitter/emitter.py` | `validate_graph(tools=tool_signatures(genome))`로 번들 툴을 등록부에 포함. `emission_manifest.json`에 `bundled_tools`, `EVAL_REPORT.md` §4에 "번들 툴" 행 |
| `emitter/templates/main.py.j2` | 번들이 있으면 `tools.build_tool_registry()`를 `ServiceRuntime(tools=...)`로 넘긴다 |
| `runtime/server.py` | `ServiceRuntime(tools: ToolRegistry | None)` — 실행기가 그 레지스트리로 `tool` 노드를 실행한다 |
| `emitter/gate.py` | 게이트가 만든 캐시(`.mypy_cache` 44MB 등)를 끝나고 지운다. `_service_files`가 이미 해시에서 제외하므로 `code_hash`·검증 결과는 그대로다 |

## 3. 검증 결과

### 3.1 정적 검증 · 테스트

```text
396 passed in 50.09s           (기존 381 + 신규 15)
ruff check: All checks passed / ruff format --check: 136 files already formatted
mypy --strict src: Success: no issues found in 67 source files
lint-imports: 4 kept, 0 broken (99 files, 498 dependencies)
check_no_graph_frameworks: OK: no graph-framework imports
```

| 파일 | 내용 |
|---|---|
| `tests/unit/emitter/test_toolbundle.py` (10) | 시그니처 표 == 빌더 표 == `tracks.setup_for("b").tool_types`, `seed:search`만 번들을 요구, Track A 트리엔 `tools/` 없음, 트리에 레지스트리·검색기·gzip·테스트 존재 + `topoforge` import 0, 두 번 생성해도 바이트 동일, 매니페스트 `bundled_tools`(12,000건), **방출 검색기가 벤치마크 검색기와 8개 질의에서 결과 동일** |
| `tests/integration/test_track_b_emit.py` (5) | `seed:search` 게이트 8단계(7 pass + `real-run-5` skip, `emit_verified=false`), 방출 트리에 엔진·프레임워크 import 없음, 부팅한 서비스의 `/v1/run` 추적에 `search`(tool) span `ok`, 빈 질의에서도 실행 실패 없음, `/v1/topology`가 `search`를 `tool`로 선언 |

### 3.2 emit gate — `seed:search` (genome `g_fbf987100e89b904`)

```text
ruff            pass
ruff-format     pass
mypy-strict     pass
pytest          pass   (방출 트리 테스트 10개: smoke 4 + schemas 2 + tools 4)
dependencies    pass   (topoforge imports: none / import ok, langgraph·langchain 없음)
boot            pass   (/healthz 200 in 568 ms — 모듈 import 시 12,000건 인덱스 구축 포함)
contract-3      pass   (3/3 200, x-trace-id, 출력 스키마 통과)
real-run-5      skip   (TF_ALLOW_REAL=1 + TF_API_KEY 없음 → emit_verified=false)
```

- 증거: `build/track_b/artifacts/gate/{ruff,ruff-format,mypy-strict,pytest,dependencies,boot,contract-3,real_run}.*`
- 트리: 매니페스트 29개 파일, `code_hash sha256:78567208ce21c560…`, `service/` 368KB(그중 `tools/` 172KB, 코퍼스 gzip 156KB)

### 3.3 실행 확인 (fixture)

```text
POST /v1/run {"input": {"in": "checkout-api disk full no space left on device"}}
spans: split(fanout, ok 0.017ms) → search(tool, ok 5.486ms) → triage(llm, ok) → rules(verifier, ok)
방출 검색 top-1: rb-0000-00 "checkout-api disk full runbook" score 19.9896  # 벤치마크와 동일
```

## 4. 검증하지 못한 것 / 가정

- `real-run-5`(실 제공자 5회)는 `skip`이다. 이 PR의 방출 검증은 `emit_verified=false`로 남는다.
- Track B의 p95·정확도·비용은 재지 않았다. 이 문서의 어떤 수도 성능 주장이 아니다.
- Docker 이미지 빌드는 데몬이 없어 확인하지 않았다(`.dockerignore`가 `tests/`만 제외하므로 `tools/`는 이미지에 포함된다).
- 코퍼스 인덱스를 모듈 import 시점에 만든다(약 175ms). 부팅 예산 5초 안이고, 첫 질의 지연을 없애려는 선택이다.

## 5. SPEC과 다른 점

없음 — §7.1 트리에 `tools/`(번들 툴을 쓸 때만)와 `bundled_tools` 매니페스트 키를 이번 구현에 맞춰 추가했다.
