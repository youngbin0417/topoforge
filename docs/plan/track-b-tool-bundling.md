# Track B 툴 동봉 에미션

| 항목 | 값 |
|---|---|
| 목표 | 게놈이 `runbook_search` 같은 번들 툴을 부를 때 `emit`이 툴 실행기·BM25 검색기·코퍼스를 `service/` 안에 함께 실어, 방출 코드가 엔진 없이 그 툴을 실행하게 한다 |
| 건드릴 파일 | `emitter/toolbundle.py`(신규), `emitter/templates/tools/runbook_search.py.j2`(신규), `emitter/{codegen,emitter}.py`, `emitter/templates/main.py.j2`, `runtime/server.py`(툴 레지스트리 주입), `emitter/gate.py`(게이트 캐시 정리) |
| 테스트 | `tests/unit/emitter/test_toolbundle.py`(신규 10), `tests/integration/test_track_b_emit.py`(신규 5) |
| 검증 명령 | `uv run pytest` · `uv run ruff check .` · `uv run ruff format --check .` · `uv run mypy --strict src` · `uv run lint-imports` · `uv run python scripts/check_no_graph_frameworks.py src` · `seed:search` 게이트 8단계 |
| 위험 | (1) 방출 검색기가 벤치마크 검색기와 순위가 갈리면 채점과 납품물이 어긋난다 → 코퍼스는 `build_corpus()` 한 곳에서만 만들고, 동등성을 테스트로 고정 (2) 게이트 3단계(mypy)가 방출 트리에 44MB 캐시를 남겨 테스트 tmpfs를 채웠다 → 게이트가 캐시를 지운다 (3) 실 제공자 실행(`real-run-5`)은 키가 없어 `skip` — 검증 완료를 주장하지 않는다 |
