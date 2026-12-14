## 무엇을

Phase 3를 붙였다: **반성 변이(R-1~R-4)** 가 실패 트레이스를 읽고 원인 노드를 고치고, **Track B(실시간 장애 트리아지)** 가 12-cause 스키마·12,000건 러너북 검색 툴·합성 데이터·macro-F1 채점기·3초/`$0.002` SLA로 돌아가며, **분기 병합**이 런타임에 들어가 `S-5.early_exit`·`S-7.decompose`·`seed:router`가 가능해졌다. `topoforge bench`/`bench-compare`가 heldout 측정과 두 트랙 구조 대조 리포트를 쓰고, 항목 평가를 **서브프로세스 샌드박스**(rlimit + env 화이트리스트)로 격리할 수 있다.

## 왜

연결된 SPEC 절: §5.4(R-1~R-4), §5.3(S-5·S-7), §5.7(샌드박스), §8.2(Track B), §8.3(두 트랙 대조), §12 Phase 3 — AC-3.1~AC-3.8.

## 검증

- [x] `make check` 4단계를 직접 실행해 통과(`make` 바이너리가 없는 환경) — `uv run pytest` **381 passed**, `ruff check` errors 0, `ruff format --check` 130 files unchanged, `mypy --strict src` no issues (66 files), `lint-imports` 4 contracts kept, `check_no_graph_frameworks` OK
- [x] 새/수정 테스트:
  - `tests/unit/mutator/test_reflective.py`(17), `tests/unit/mutator/test_structural.py`(+4: S-5·S-7)
  - `tests/unit/runtime/test_executor.py`(+5: merge join 1브랜치·vote 2브랜치·repair 3경로)
  - `tests/unit/benchmarks/test_track_b_{scoring,dataset}.py`(22), `tests/unit/test_verify_claims.py`(5)
  - `tests/integration/test_track_b_bench.py`(8), `tests/integration/test_sandbox.py`(3, `-m sandbox`)
- [x] 증거 경로: `docs/phase3-verification.md`(AC 표·재현 명령·미검증 목록), `bench/bench-{a,b}-heldout/report.md`, `bench/compare/report.md`(gitignore, 로컬 재현), `runs/ablation/2026-12-14T22-06-21/summary.md`
- [x] `[T2]` 항목(AC-3.1·AC-3.2): **미실행** — 실 키/예산 승인 전에는 `fixture`·`simulated` 수치를 성능으로 쓰지 않는다. 경로(`bench --split heldout`)와 계산은 준비됨
- [x] 실패 경로 실제 실행: 1 ms 데드라인 샌드박스가 항목을 `status="harness_error"`이자 **실패**로 계상(`test_a_sandbox_death_is_a_failed_item_not_a_pass`), verifier repair가 실패하면 통과로 두지 않음, `verify_claims.py`가 `provider_mode` 없는 표·§1의 fixture 수치를 거부(단위 테스트 5건)
- [x] emit gate 8단계: 7 pass + `real-run-5` skip → `emit_verified: false`(AC-3.5)
- [x] PR CI 초록불은 실측 통과가 아님을 확인 (이 저장소에는 `.github/workflows`가 없어 자동 CI는 돌지 않는다 — `make check`·`make verify-claims`가 같은 검사를 로컬에서 한다)
- [ ] Docker(AC-3.4): 이 환경에 데몬이 없어 **미검증**. `make docker-check`와 multi-stage/non-root/HEALTHCHECK `Dockerfile.j2`는 준비됨

### AC 상태

| AC | 상태 |
|---|---|
| AC-3.1 Track A heldout [T2] | 미검증 — heldout 생성기·bench 경로만 완료 |
| AC-3.2 Track B heldout [T2] | 미검증 — `simulated`로 파이프라인 검증(macro-F1 0.933·p95 30.9 ms·$0.0016, 모델 아님) |
| AC-3.3 반성 ablation | 부분 — R 제거 시 fitness −0.135 (5/5 시드 하락), 95% CI 0.018 겹침 |
| AC-3.4 Docker | 미검증 — 데몬 부재 |
| AC-3.5 emit_verified 8단계 | 충족(T0) |
| AC-3.6 verify_claims | 충족(T0) — 산출 리포트 4건 OK |
| AC-3.7 두 트랙 구조 대조 | 부분 — 표·설명 자동 생성, Track B는 §8.3과 부분 일치, Track A는 fixture로 대조 불가(설명 기록) |
| AC-3.8 quickstart | 부분 — `make` 없이 단계별 실행 전부 통과, `make` 자체는 미실행 |

## SPEC과 다른 점

1. **R-3 형태**: SPEC은 `verifier + 엔트리 loop-back`, `max_loop_iterations=1`을 적는다. 이 IR에서 루프백은 문자열 엔트리로 boolean(`ok`)을 되돌려야 해 타입이 맞지 않는다(V-04). 그래서 **복구를 verifier 안에서 1회** 수행하고(`_repair_once`), 그래프 변경은 verifier 삽입(또는 기존 verifier의 `on_fail` 승격)이다. 재시도 상한 1회는 동일 — SPEC §5.4 문구 수정이 필요하다.
2. **R-4 주입**: 시스템 프롬프트를 템플릿 렌더하지 않으므로 `{retrieved}` 슬롯 대신 `retrieved` 입력 포트 + 한 문장.
3. **R-1 길이 상한**: 현재 프롬프트의 +20%로 계산하되 최소 한 문장(180자)을 허용 — 200자 프롬프트에서 순수 20%는 교정 문장보다 작다.
4. **S-5 조건**: “결정 가능한 조건”을 입력 길이(≤6,000자)로 구현(payload 전체 대상 `matches` 술어). 도메인 필드명을 가정하지 않기 위함.
5. **`provider_mode="simulated"` 추가**: `fixture`는 Track B에서 순위 신호가 0이라 구조 실험이 불가능. 라벨을 읽고 결함률을 모델링한 결정적 대역이며 `fixture`와 동일하게 성능 주장 불가(`verify_claims.py`가 §1에서 차단).
6. **아카이브 p95 비교**: `max(1 ms, 1%)` 이내 차이는 동률로 보고 `genome_hash`로 넘긴다. SPEC §6.2의 `cost → p95 → hash` 순서에 대한 유일한 예외이며, 없으면 AC-2.6(비트 동일)이 wall-clock에 깨진다.
7. **Track A heldout 생성기 추가**(`HELDOUT_SEED=20261219`, 120건) — §8.1의 heldout이 없어 AC-3.1을 잴 수 없었다. 골든 20건은 변경 없음.
8. **Track B 러너북**: 12k 문서를 프롬프트에 넣는 대신 `runbook_search` 툴로 접근(3초/2k 토큰 예산). SPEC §8.2 입력 서술과 다르다.

## 남은 일

- `TF_ALLOW_REAL=1` + `TF_MAX_USD`로 Track A/B heldout 1회 측정 → AC-3.1·AC-3.2를 `[T2]`로
- Docker 환경에서 `make docker-check`
- AC-3.3 표본 확대 재측정(10시드·120문항)
- 러너북 툴을 동봉한 Track B 에미션(툴 레지스트리 방출)
- PR 크기: N-11(≤400줄)을 크게 넘는다(약 5.7k줄 추가). Phase 3을 단일 PR로 요청받아 한 번에 올렸고, 리뷰는 커밋 단위(runtime → mutator → benchmarks → evolution/cli → eval sandbox → tests/docs)를 권한다.
