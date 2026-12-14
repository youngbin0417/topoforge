# Phase 2 — 진화 엔진·ASHA·MAP-Elites (계획)

## 목표

`mutator/`(S-1..S-4, C-1) + `eval/`(runner·ASHA·cache·budget) + `archive/`(MAP-Elites·pareto)를
붙여 `topoforge evolve`가 `runs/{run_id}/`에 세대 아티팩트·아카이브·파레토를 남기게 한다.
(SPEC §5, §6, §9~10, §12 Phase 2 / AC-2.1~2.8)

## 건드릴 파일

- `src/topoforge/mutator/{__init__,base,structural,crossover,selection}.py` (신규)
- `src/topoforge/eval/{__init__,dataset,metrics,runner,cache,scheduler,budget}.py` (신규)
- `src/topoforge/archive/{__init__,map_elites,pareto}.py` (신규)
- `src/topoforge/evolution/{__init__,engine,artifacts}.py` (신규)
- `src/topoforge/config.py` (신규: `topoforge.toml` 로더)
- `src/topoforge/seeds.py` (seed:naive, seed:parallel 추가 — 진화 출발점)
- `src/topoforge/benchmarks/track_a/dataset.py` (dev 스플릿 생성기)
- `src/topoforge/cli.py` (`evolve`, `archive ls`, `pareto`)
- `.importlinter`, `Makefile`, `docs/phase2-evolution-verification.md`

## 테스트

- `tests/unit/mutator/` — 연산자별 적용/전제 불충족/lineage, 교차
- `tests/integration/test_mutation_fuzz.py` — AC-2.1(1,000회, 폐기율 < 50%)·AC-2.2(진단 코드)
- `tests/integration/test_asha_budget.py` — AC-2.3(항목-평가 ≤ 45%, 같은 best)
- `tests/integration/test_budget_guard.py` — AC-2.7(`budget_truncated`)
- `tests/integration/test_reproducibility.py` — AC-2.6(동일 시드 → 동일 genome_id·pass_rate)
- `tests/unit/archive/` — 로그빈·사전식 교체·파레토
- `tests/integration/test_evolve.py` — 엔드투엔드 진화 + CLI

## 검증 명령

```
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy --strict src
uv run lint-imports
uv run python scripts/check_no_graph_frameworks.py src
```

## 위험

1. **T2 미확보**: AC-2.4·AC-2.8은 실 제공자 실행이 필요하다. 키가 없으므로 fixture/시뮬레이션으로
   수치를 만들지 않고, 코드·테스트·아티팩트 경로만 준비하고 보고에 "미검증"으로 남긴다.
2. **연산자 적용률**: S-5(early_exit)·S-7(decompose)는 런타임에 분기 병합 의미가 없어(join이
   건너뛴 브랜치에서 시작 불가) 지금 넣으면 조용한 의미 변경이 된다. Phase 3로 미룬다.
3. **아카이브 커버리지**: fixture 비용은 0이라 8칸 채움(AC-2.5)은 실측 실행에서만 의미가 있다.
   메커니즘은 단위 테스트로 고정한다.
