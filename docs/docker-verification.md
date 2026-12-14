# Docker 세팅 점검·보완 기록

작성 기준 커밋: `main` `ab25590` (PR #6 머지 직후) + 이 PR의 변경.
이 문서는 **무엇을 확인했고 무엇을 확인하지 못했는지**를 나눠 적는다. Docker 데몬이 없는 환경에서
작업했으므로, 이미지 빌드·기동은 **미검증**으로 남긴다.

## 1. 이 환경

| 항목 | 값 |
|---|---|
| `docker` 실행 파일 | 없음 (`docker: not found`) |
| `/var/run/docker.sock` | 없음 |
| `make` | 없음 — Makefile 타겟은 레시피를 셸로 직접 풀어 `sh -n` 문법 검사와 명령 단위 실행으로 확인했다 |
| 대신 가능한 것 | 정적 검사, 빌드 컨텍스트 시뮬레이션, 컨텍스트만으로 만든 venv 기동, 스텁 엔드포인트로 real 모드 왕복 |

## 2. 점검 결과 (문제 → 조치)

| # | 발견 | 조치 |
|---|---|---|
| 1 | `Dockerfile.j2`의 `CMD`가 `--port 8000`을 고정해 `TF_PORT`를 무시했다. `EXPOSE`/`HEALTHCHECK`도 8000 고정 | `CMD ["python", "main.py"]`로 바꿔 `config.load_settings()`의 `TF_HOST`/`TF_PORT`를 따르게 하고, `HEALTHCHECK`가 `TF_PORT`를 읽도록 수정. `ENV TF_HOST=0.0.0.0 TF_PORT=8000` 기본값 명시 |
| 2 | `uv sync --no-dev`가 프로젝트 자체를 설치해 빌드 백엔드(hatchling)를 이미지에 끌어들였다(게이트도 이 경로를 검증하지 않았다) | `--no-install-project`로 의존성만 설치. 서비스는 `/app`을 cwd로 `.venv/bin`의 `PATH`만으로 동작함을 확인 |
| 3 | `.dockerignore` 생성 문자열이 `tests/ artifacts/ .env __pycache__/` 4줄뿐 — `.venv`, `*.pem`, `*.key`, `.pytest_cache` 등이 컨텍스트에 들어갈 수 있었다 | 템플릿(`dockerignore.j2`)으로 분리하고 시크릿·로컬 상태·Dockerfile 자체를 제외. `!.env.example`로 문서 파일은 유지 |
| 4 | `docker-compose.yml`이 아예 없어서 "환경변수 전달"이 `docker run -e` 한 줄에만 의존했다 | `docker-compose.yml.j2` 신설: `TF_*` 전체를 `${VAR:-기본값}`으로 전달, `.env` 자동 로드, 키 파일 마운트 주석 제공 |
| 5 | API 키가 `docker run -e TF_API_KEY=...`로만 전달 가능 → 셸 히스토리·`docker inspect`에 노출 | `TF_API_KEY_FILE` 지원(`config.py.j2`). 파일이 있으면 변수 없이 읽고, `api_key_source`로 출처만 로그에 남긴다. 게이트 real-run 단계도 이 변수를 전달·인정 |
| 6 | real 모드에서 어떤 엔드포인트가 잡혔는지 컨테이너 로그로 알 수 없었다 | 기동 시 한 줄: `provider mode=real base_url=... key_source=env listen=0.0.0.0:8000` (키 값은 절대 출력하지 않음) |
| 7 | **커스텀 엔드포인트면 실행이 500으로 죽었다**: 게이트웨이(vLLM·Ollama·사내 프록시)가 응답에 자기 모델 id를 넣으면 `cost.py` 단가표에 없어 `PricingError` → 노드 실패 → 500 | `OpenAICompatProvider`가 응답 모델 id를 모를 때 **요청한 모델의 단가**로 계산하고 경고를 한 번 남긴다(0원으로 속이지 않는다). 요청 모델도 모르면 기존대로 `PricingError` |
| 8 | `make docker-check`가 실패하면 컨테이너가 남았다 | `trap`으로 정리. `TF_PORT` 오버라이드, 이미지에 `tests/`·`.env`가 없는지, `docker inspect`의 health 상태까지 확인하도록 확장 |
| 9 | Track B 번들(`tools/` + 12,000건 gzip)이 이미지에서 도는지 확인할 수단이 없었다 | `make docker-check-b`: 이미지 안에서 `search_runbook`·`build_tool_registry` 실행. 데몬 없이도 `make docker-context`가 컨텍스트 포함 여부를 검사 |

## 3. 데몬 없이 확인한 것 (재현 명령)

### 3.1 빌드 컨텍스트에 무엇이 들어가는가

```bash
uv run topoforge emit seeds/track_a/seed_verified.json --out build/track_a --no-gate
uv run python scripts/check_docker_context.py build/track_a/service

uv run python scripts/dump_seed.py --track b --seed seed:search --out build/track_b/seed_search.json
uv run topoforge emit build/track_b/seed_search.json --out build/track_b --track b --no-gate
uv run python scripts/check_docker_context.py build/track_b/service
```

결과(이 PR 시점):

- Track A 컨텍스트 19개 파일 / 157 KiB, Track B 22개 파일 / 277 KiB.
- Track B 컨텍스트에 `tools/runbook_search.py`, `tools/data/runbooks.jsonl.gz`(157,884 B) 포함.
- `tests/`, `artifacts/`, `.env`, `*.pem`, `.venv`, 캐시 디렉터리는 컨텍스트에서 제외.
- 컨텍스트 안 어떤 `.py`도 `topoforge`를 import하지 않음.
- Dockerfile 검사: 멀티스테이지 2단계, `USER app`, uid 10001, `HEALTHCHECK ... /healthz`, `uv sync --no-dev`, 키/엔드포인트가 `ENV`에 박혀 있지 않음.
- `scripts/check_docker_context.py`는 컨텍스트에 번들이 빠지면 실패한다(`tests/unit/test_docker_setup.py`가 `tools/`를 ignore에 넣어 실패하는지 검증).

### 3.2 컨텍스트만으로 이미지와 같은 방식으로 기동

`.dockerignore`가 남기는 파일만 복사 → Dockerfile 빌더와 같은 `uv sync --no-dev --no-cache
--no-install-project` → 이미지의 `CMD`(`python main.py`)와 같은 환경으로 기동.

| 트랙 | `uv sync` | `/healthz` | `/v1/run` | `.venv` 크기 |
|---|---|---|---|---|
| A | rc 0 | 200 (0.8 s) | 200, `provider_mode="fixture"` | 32 MB |
| B | rc 0 | 200 (1.0 s, 12,000건 인덱스 포함) | 200, `provider_mode="fixture"` | 32 MB |

→ `tests/`·`artifacts/`가 없는 컨텍스트만으로도 두 트랙 모두 부팅·응답한다. Track B는 번들
코퍼스를 이미지 안 경로(`tools/data/...`)에서 읽는다.

### 3.3 커스텀 Base URL + API 키가 실제로 프로바이더까지 도달하는가

로컬 스텁 OpenAI 호환 서버를 띄우고, 방출 서비스를 `TF_PROVIDER_MODE=real`로 기동해
`POST /v1/run`을 호출했다. 스텁이 실제로 받은 요청:

| 케이스 | 스텁이 본 요청 | Authorization | `/v1/run` | 기동 로그 |
|---|---|---|---|---|
| `TF_BASE_URL=.../v1` + `TF_API_KEY` | `POST /v1/chat/completions` | `Bearer sk-verify-env` | 200 (`real`) | `mode=real base_url=... key_source=env` |
| `TF_BASE_URL=.../v1` + `TF_API_KEY_FILE=<파일>` | `POST /v1/chat/completions` | `Bearer sk-from-file` | 200 (`real`) | `mode=real ... key_source=file` |

경로 확인: `TF_BASE_URL`은 **`/v1`까지 포함**해야 한다(예: `http://vllm:8000/v1`). 응답의
`model`이 단가표에 없는 게이트웨이 모델이어도 위 7번 조치 덕분에 200으로 끝난다.

## 4. 확인하지 못한 것 (Docker 데몬 필요)

| 항목 | 상태 | 데몬이 있는 환경에서 할 일 |
|---|---|---|
| 이미지 빌드 성공 | **미검증** | `make docker-check` |
| 이미지 크기 < 300 MB (AC-3.4) | **미검증** (추정: `python:3.12-slim` + `.venv` 32 MB + 바이트코드 → 180~220 MB) | `docker images topoforge-service:check` |
| 컨테이너 `HEALTHCHECK` 통과 | **미검증** (Dockerfile·compose 문구와 `TF_PORT` 처리만 검토) | `make docker-check`가 `docker inspect`의 `State.Health.Status`를 확인 |
| 컨테이너 안 `/v1/run` 200 | **미검증** | `make docker-check` |
| `TF_PORT` 오버라이드 동작 | **미검증**(프로세스 레벨에서는 확인) | `make docker-check`의 두 번째 기동(`-e TF_PORT=9000`) |
| Track B 이미지에서 번들 툴 실행 | **미검증**(컨텍스트 시뮬레이션에서는 확인) | `make docker-check-b` |
| `docker compose up` | **미검증** | `make docker-up` |

## 5. SPEC §7.4와 다르게 간 지점

- SPEC은 `uv sync --frozen --no-dev`를 적었지만, 방출 트리에는 `uv.lock`이 없다(게이트는 락 없이
  돌고 `code_hash`는 트리 파일만 센다). 그래서 빌드 시점 결정성은 `pyproject.toml` 범위에
  의존한다. 락을 방출물에 넣는 일은 별도 결정(방출 해시·재현성 계약)이 필요해 이 PR에서
  건드리지 않았다.
- SPEC의 `HEALTHCHECK` 예시는 `httpx`를 쓰지만, 기본 이미지에 이미 있는 표준 라이브러리
  `urllib.request`로 같은 `/healthz` 200 검사를 한다(의존성 추가 없음).
- 단가표(`cost.py`)는 그대로 두었다. 커스텀 게이트웨이 모델의 **정확한** 단가를 넣는 길은
  SPEC이 말하는 `config/pricing.toml`(Phase 2)이며, 지금은 "요청 모델 단가로 계산 + 경고"까지만 한다.
