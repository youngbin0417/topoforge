# bench-compare 리포트 · 파레토 SVG

- **목표**: `topoforge bench-compare`가 구조 대조 한 장 대신 (1) 단일 프롬프트 베이스라인 vs 진화
  그래프 vs 파레토 프론티어 후보를 `[T0]`/`[T2]` 근거 등급과 함께 비교하는 `report.md`, (2) 순수
  stdlib로 그린 파레토 차트 `pareto.svg`를 같은 디렉터리에 쓰게 한다 (AC-3.7 확장).
- **건드릴 파일**: `evolution/structure.py`(§8.3 대조 helper 분리) · `evolution/pareto_chart.py`(SVG) ·
  `evolution/compare_report.py`(run 로딩 + Markdown) · `evolution/bench.py`(재노출) ·
  `evolution/engine.py`+`evolution/artifacts.py`(`artifacts/baselines.json` 기록) · `cli.py`
  (`bench-compare --report-dir/--x-axis`) · `README.md`
- **테스트**: `tests/unit/evolution/test_pareto_chart.py`(XML 파싱·점 종류·이스케이프·툴팁) ·
  `tests/unit/evolution/test_compare_report.py`(베이스라인 표기·`[T0]`/`[T2]`·프론티어/지배 구분·
  verify_claims) · `tests/integration/test_bench_compare_report.py`(CLI가 `.md`/`.svg`를 실제 생성,
  evolve가 베이스라인을 남김)
- **검증**: `uv run pytest`, `ruff check`, `ruff format --check`, `mypy --strict src`, `lint-imports`,
  `check_no_graph_frameworks.py`, fixture run 2개로 `bench-compare` 1회 실행 + `verify_claims.py`
- **위험**: (1) 비교 리포트가 `[T0]` 수치를 실측처럼 보이게 하는 것 → 요약에는 `real`만 수치 허용,
  모든 표에 `provider_mode`·`n_items` 열. (2) run마다 `n_items`가 다를 수 있다(ASHA 마지막 rung) →
  행마다 `n_items`를 찍고 불일치를 경고. (3) `.github/workflows/ci.yml`(untracked)은 건드리지 않는다.
