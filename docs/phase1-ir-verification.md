# Phase 1 — IR 스캐폴딩 검증 기록

| 항목 | 값 |
|---|---|
| 실행일 | 2026-12-14 |
| 범위 | `pyproject.toml`, `.gitignore`, `src/topoforge/__init__.py`, `src/topoforge/ir/**`, `tests/unit/ir/**`, SPEC §2.4·§11·§14 / AGENTS §1.1·§2.1·§3.3·§6.4·§9.6 반영 |
| 실행 환경 | Python 3.12.16 · pydantic 2.14.4 · uv 0.7.21 · ruff 0.17.7 · mypy 2.4.1 · pytest 9.2.0 · openai 3.68.0 |
| 국면 | [T0] 구조 검증 (fixture 없음, LLM 호출 없음) |

## 1. 재현 명령 (이 4줄이 전부)

```bash
cd projects/topoforge
uv sync
uv run pytest            # 103 passed
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict src
```

## 2. 실행 결과

### `uv run pytest`

```text
103 passed in 0.17s
```

| 파일 | 테스트 수 |
|---|---|
| `tests/unit/ir/test_types.py` | 27 |
| `tests/unit/ir/test_validate.py` | 30 |
| `tests/unit/ir/test_nodes.py` | 22 |
| `tests/unit/ir/test_genome.py` | 13 |
| `tests/unit/ir/test_schema.py` | 8 |
| `tests/unit/ir/test_purity.py` | 3 |
| **합계** | **103** |

### `uv run pytest --cov=topoforge.ir` (AC-1.1: ≥ 90%)

```text
Name                           Stmts   Miss Branch BrPart  Cover
----------------------------------------------------------------
src/topoforge/ir/__init__.py       7      0      0      0   100%
src/topoforge/ir/genome.py        37      0      0      0   100%
src/topoforge/ir/graph.py         25      0      0      0   100%
src/topoforge/ir/nodes.py        141      1     12      0    99%
src/topoforge/ir/types.py        118      4     74      4    96%
src/topoforge/ir/validate.py     150      3    106      2    98%
----------------------------------------------------------------
TOTAL                            478      8    192      6    98%
```

미커버 8줄: `nodes.NodeBase.outputs` 기본 구현(추상 노드 미사용), `types._assignable`의 도달 불가 분기,
`validate`의 중복 V-02 조기 반환 경로 3줄.

### `uv run ruff check .` / `uv run ruff format --check .`

```text
All checks passed!
17 files already formatted
```

`SPEC.md`·`AGENTS.md`는 `extend-exclude`로 포맷 대상에서 뺐다 — 계약 문서의 참조 코드 블록을
포맷터가 조용히 고치지 않게 하기 위해서다.

### `uv run mypy --strict src`

```text
Success: no issues found in 7 source files
```

## 3. SPEC §4.9 23개 케이스 대응

| # | 케이스 | 테스트 |
|---|---|---|
| 1 | `integer → number` | `test_types_integer_assignable_to_number` |
| 2 | `number → integer` | `test_types_number_not_assignable_to_integer` |
| 3 | `enum{a,b} → enum{a,b,c}` | `test_types_narrow_enum_assignable_to_wider_enum` |
| 4 | `enum{a,c} → enum{a,b}` | `test_types_enum_with_extra_value_rejected_with_v05_reason` |
| 5 | `enum → string` | `test_types_enum_assignable_to_string` |
| 6 | 잉여 필드 → 닫힌 object | `test_types_object_with_extra_field_rejected_by_closed_target` |
| 7 | 잉여 필드 → 열린 object | `test_types_object_with_extra_field_allowed_by_open_target` |
| 8 | `any → string` | `test_types_any_not_assignable_to_string` |
| 9 | 임의 타입 → `any` | `test_types_any_target_accepts_every_type` (5개 parametrize) |
| 10 | `array<int> → array<number>` | `test_types_array_is_covariant` |
| 11 | 정상 2노드 그래프 | `test_validate_two_llm_graph_has_no_diagnostics` |
| 12 | 게놈 해시 안정성 | `test_genome_content_hash_is_stable_for_same_structure` |
| 13 | `text` → `object` 포트 | `test_validate_text_into_object_port_reports_v04` |
| 14 | 미연결 입력 | `test_validate_unconnected_input_reports_v03` |
| 15 | 없는 포트 | `test_validate_unknown_input_port_reports_v02` (+ 출력 포트·노드 변형 2개) |
| 16 | 미등록 툴 | `test_validate_unregistered_tool_reports_v09` |
| 17 | 레지스트리 등록 시 | `test_validate_registered_tool_clears_v09` |
| 18 | fanout 3 → join 2 | `test_validate_fanout_join_arity_mismatch_reports_v08` |
| 19 | 고아 노드 | `test_validate_orphan_node_reports_v10` |
| 20 | 라우터 없는 순환 | `test_validate_unguarded_cycle_reports_v06` (+ self-loop 변형) |
| 21 | `is_loop_head` 라우터 순환 | `test_validate_loop_head_cycle_with_iterations_passes` |
| 22 | JSON 왕복 | `test_genome_survives_json_round_trip` |
| 23 | `to_json_schema()` 형태 | `test_schema_object_has_type_properties_required_and_additional` |

## 4. 진단 코드별 테스트 (AC-1.2: 각 코드에 통과 1 + 실패 1)

| 코드 | 실패 케이스 | 통과 케이스 |
|---|---|---|
| V-01 | `test_validate_missing_entry_reports_v01` | 모든 정상 그래프 테스트 |
| V-02 | `..._unknown_input_port_...`, `..._unknown_output_port_...`, `..._unknown_edge_node_...` | `test_validate_two_llm_graph_has_no_diagnostics` |
| V-03 | `test_validate_unconnected_input_reports_v03` | `test_validate_verified_seed_graph_has_no_diagnostics` |
| V-04 | `..._text_into_object_port_...`, `..._any_into_string_port_...`, `..._closed_object_extra_field_...` | `test_validate_verified_seed_graph_has_no_diagnostics` |
| V-05(태그) | 위 3개 + `test_types_enum_with_extra_value_rejected_with_v05_reason` | `test_types_object_with_extra_field_allowed_by_open_target` |
| V-06 | `..._unguarded_cycle_...`, `..._self_loop_...`, `..._loop_without_iterations_...` | `test_validate_loop_head_cycle_with_iterations_passes` |
| V-07 | `..._gate_on_non_router_...`, `..._unknown_branch_...` | `test_validate_loop_head_cycle_with_iterations_passes` |
| V-08 | `test_validate_fanout_join_arity_mismatch_reports_v08` | `test_validate_fanout_join_fully_wired_passes` |
| V-09 | `test_validate_unregistered_tool_reports_v09` | `test_validate_registered_tool_clears_v09` |
| V-10 | `test_validate_orphan_node_reports_v10` | `test_validate_two_llm_graph_has_no_diagnostics` |
| V-11 | `test_validate_output_pointing_at_missing_port_reports_v11` | `test_validate_verified_seed_graph_has_no_diagnostics` |
| V-12 | `test_validate_empty_outputs_reports_v12` | `test_validate_two_llm_graph_has_no_diagnostics` |
| V-13 | `..._two_writers_on_one_port_...`, `..._entry_input_written_by_non_loop_edge_...` | `test_validate_loop_head_cycle_with_iterations_passes` |
| V-14 | `test_validate_json_schema_rule_without_schema_reports_v14` | `test_validate_verified_seed_graph_has_no_diagnostics` |
| W-01 | `..._structured_output_leaving_as_graph_output_...`, `..._to_non_verifier_...` | `test_validate_verified_seed_graph_has_no_diagnostics` |
| W-02 | **IR 아님** — SPEC §4.6대로 emit preflight에서 검증 (Phase 1 후반 `emitter/gate.py`) | — |
| W-03 | `test_validate_unconnected_fanout_branch_warns_w03` | `test_validate_fanout_join_fully_wired_passes` |

## 5. SPEC과 다르게 구현한 점

1. **V-05 해결법 힌트 추가** (SPEC §4.2 코드 블록도 같은 내용으로 갱신).
   규칙표(§4.6)는 V-05 메시지에 해결법을 담으라고 요구하는데 참조 구현에는 태그만 있었다.
   이제 메시지 끝에 `declare output_schema on the producer node` / `widen the target enum…` /
   `set open=true on the target…`가 붙고, 테스트가 그 문구를 검사한다.
2. **`to_json_schema`의 마지막 `raise AssertionError`를 `case _:` 가드로 이동.**
   `mypy --strict`(warn_unreachable)가 Literal 전체를 덮은 match 뒤의 문장을 도달 불가로 판정한다.
   동작은 동일하고, 새 `TypeKind`가 생기면 `pragma: no cover` 자리에서 즉시 실패한다.
3. **pydantic 모델 기본값을 `Field(default_factory=...)`로.** (`RetryPolicy()`, `ModelPolicy()`,
   `BudgetSpec()`, `Lineage()`) — ruff `B008`(호출식 기본값) 회피. 의미 변화 없음.
4. **`ModelPolicy` 기본 tier 표를 `_default_tiers()` 함수로 분리.** `dict[ModelTier, str]` 키 타입을
   mypy가 만족시키기 위해서.
5. **`_assignable`의 `allowed` dict에 타입 주석 추가** (`dict[str, type | tuple[type, ...]]`).
   `isinstance(..., want)` 인자 타입 오류 해소.
6. **소스는 `ruff format` 적용본.** SPEC 코드 블록과 줄바꿈·괄호만 다르고 토큰은 같다.

## 6. 알려진 한계 (다음 작업)

- `Graph.nodes`/`outputs` 같은 중첩 dict는 pydantic frozen이 막지 않는다(얕은 freeze).
  `test_graph_nested_dicts_are_shallow_frozen`으로 현재 동작을 고정했다. 변이 파이프라인은
  반드시 `model_copy`로 새 객체를 만들고, 깊은 freeze는 Phase 2에서 검토한다.
- `ir/schema.py`(TopoType → pydantic 모델 동적 생성, SPEC §4.8)는 이번 범위에 넣지 않았다.
  `to_json_schema()`는 `types.py`에 있으므로 방출 코드 생성 전까지는 충분하다.
- `import-linter` 계약과 pre-commit 시크릿 스캔은 아직 파일이 없다. 현재 IR 순수성은
  `tests/unit/ir/test_purity.py`(AST 검사)가 대신 지킨다.
- W-02(타임아웃 합 > 예산)는 emit preflight 몫이라 IR 테스트에 없다 — 의도된 공백.
