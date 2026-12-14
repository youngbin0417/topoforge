# Phase 3 — 반성 변이 · 2트랙 대조 · 서비스 하드닝

| 항목 | 값 |
|---|---|
| 목표 | SPEC §5.4 R-1..R-4, §8.2 Track B, §12 AC-3.1..AC-3.8을 수직 슬라이스로 연결한다 |
| 건드릴 파일 | `mutator/reflective.py`(신규), `mutator/structural.py`(S-5·S-7), `runtime/executor.py`(분기 병합·verifier repair), `seeds.py`(`seed:router`·Track B 시드), `benchmarks/track_b/**`(신규), `eval/{dataset,runner,results}.py`, `evolution/engine.py`, `evolution/bench.py`(신규), `cli.py`(`bench`), `scripts/{reflective_ablation,verify_claims}.py`, `Makefile`, `docs/phase3-verification.md` |
| 테스트 | `tests/unit/mutator/test_reflective.py`, `tests/unit/mutator/test_structural.py`(확장), `tests/unit/runtime/test_executor.py`(확장), `tests/unit/benchmarks/test_track_b_{scoring,dataset}.py`, `tests/integration/test_track_b.py`, `tests/integration/test_bench_cli.py` |
| 검증 명령 | `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy --strict src`, `uv run lint-imports`, `uv run python scripts/check_no_graph_frameworks.py src` |
| 위험 | (1) join 의미 확장이 기존 `S-2` fanout 그래프의 의미를 조용히 바꾸지 않게 vote는 최소 2입력 유지 (2) R-3의 SPEC 루프백 형태는 런타임이 지원하지 않아 verifier 내부 1회 repair로 대체 — PR 본문에 차이 기록 (3) Docker 데몬 부재로 AC-3.4는 미검증으로 남김 |
