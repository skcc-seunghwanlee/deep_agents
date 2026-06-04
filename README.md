# Deep Agents FastAPI 샘플

FastAPI로 **문서 검토용 Deep Agents 서비스**를 구성하는 샘플입니다. 사용자는 thread를 만들고 `.md`/`.txt` 파일을 첨부한 뒤 메시지를 보내며, 에이전트는 workspace의 `/inputs` 문서를 읽고 `/work`, `/research`, `/outputs`에 산출물을 남깁니다.

```text
FastAPI Adapter
  -> Application Services
  -> Agent Service
  -> deepagents / model provider / tools
  -> Repository + Storage + Workspace
```

## 무엇을 보여주나

- FastAPI endpoint와 service/repository/storage 계층 분리
- 첨부 파일을 agent workspace(`/inputs`)로 연결하는 방식
- OpenAI/Ollama provider로 실제 LLM을 붙이는 방식
- DeepAgents filesystem state 연동: `/inputs` seed, `/outputs` 저장, `/research` 검색 결과 저장
- 검색 tool(`search_reference`)과 human-in-the-loop approval 흐름
- SQLite/in-memory persistence, local file storage, CLI 데모

## 핵심 코드 위치

- `src/sample_agents/agents/factory.py`: DeepAgents 생성 지점입니다. 모델, tool, instruction, subagent 정의를 `create_deep_agent`에 연결합니다.
- `src/sample_agents/services/agent_service.py`: 앱 workspace와 DeepAgents `files` state를 연결하고, 검색 tool/approval/실행 이력을 조율합니다.
- `src/sample_agents/app.py`: FastAPI endpoint, dependency wiring, HTTP error mapping을 담당합니다.
- `src/sample_agents/services/attachment_service.py`: 업로드 파일을 local storage와 `/inputs` workspace에 연결하고 재시작 시 복원합니다.
- `src/sample_agents/persistence/`: SQLite/in-memory repository와 schema를 제공합니다.
- `src/sample_agents/cli_chat.py`: 발표/로컬 검증용 대화형 CLI입니다.

`DeepAgentFactory`는 Deep Agents 정의의 진입점이지만, 실제 서비스 관점의 핵심은 `AgentService`입니다. `AgentService`가 첨부 파일을 DeepAgents filesystem에 seed하고, 반환된 `/outputs` 파일을 앱 workspace에 저장하며, 검색/승인/실행 이력을 연결합니다.

## 1. OpenAI provider로 실행

### 1.1 의존성 설치

```bash
python3.11 -m venv .venv
source .venv/bin/activate
unalias python 2>/dev/null || true
./.venv/bin/python -m pip install -U pip
./.venv/bin/python -m pip install -e ".[openai,test]"
./.venv/bin/python -m pip show openai langchain-openai deepagents
```

`pip show`의 `Location`이 반드시 현재 프로젝트의 `.venv/.../site-packages`여야 합니다. macOS/zsh에서 `python` alias가 시스템 Python을 가리키면 `cffi` uninstall 오류가 날 수 있으므로, 설치/실행은 `./.venv/bin/python -m ...` 형식을 권장합니다.

### 1.2 OpenAI 연결 확인

먼저 인증서와 OpenAI API 연결을 확인합니다.

```bash
./.venv/bin/python -m pip install -U certifi
export SSL_CERT_FILE="$(./.venv/bin/python -c 'import certifi; print(certifi.where())')"
export REQUESTS_CA_BUNDLE="$SSL_CERT_FILE"
export OPENAI_API_KEY="sk-..."

./.venv/bin/python - <<'PY'
import os
import httpx
headers = {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"}
r = httpx.get("https://api.openai.com/v1/models", headers=headers, timeout=10)
print(r.status_code)
print(r.text[:300])
PY
```

판단 기준:

- `200`: SSL, 네트워크, API key 인증이 모두 정상입니다.
- `401`: TLS 연결은 됐지만 API key가 없거나 잘못됐습니다.
- `429 insufficient_quota`: key는 유효하지만 프로젝트/조직의 billing, credit, usage limit 문제가 있습니다.
- `CERTIFICATE_VERIFY_FAILED`: 현재 Python이 인증서 체인을 신뢰하지 못합니다. 위 `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE` export를 서버 실행 터미널에도 적용하세요.
- 회사망/VPN/Zscaler/프록시 환경이면 회사 루트 CA PEM을 받아 `SSL_CERT_FILE=/path/to/company-root-ca.pem`로 지정해야 할 수 있습니다.

### 1.3 서버 실행

`200` 확인이 끝난 **같은 터미널**에서 서버를 실행합니다.

```bash
export SSL_CERT_FILE="$(./.venv/bin/python -c 'import certifi; print(certifi.where())')"
export REQUESTS_CA_BUNDLE="$SSL_CERT_FILE"
export MODEL_PROVIDER=openai
export MODEL_NAME=gpt-4.1-mini
export OPENAI_API_KEY="sk-..."

./.venv/bin/python -m uvicorn main:app --reload
```

다른 터미널에서 CLI를 실행합니다.

```bash
cd /path/to/deep_agents
./.venv/bin/python -m sample_agents.cli_chat
```

## 2. Ollama provider로 실행

```bash
python3.11 -m venv .venv
source .venv/bin/activate
./.venv/bin/python -m pip install -U pip
./.venv/bin/python -m pip install -e ".[ollama,test]"

export MODEL_PROVIDER=ollama
export MODEL_NAME=qwen2.5:7b
export OLLAMA_BASE_URL=http://localhost:11434
./.venv/bin/python -m uvicorn main:app --reload
```

## 3. CLI 데모

대화형 CLI는 FastAPI 서버를 HTTP로 호출합니다. 서버가 먼저 떠 있어야 합니다.

```bash
./.venv/bin/python -m sample_agents.cli_chat
```

추천 입력 순서:

```text
/attach examples/data/sample_policy.md
이 문서 요약하고 리스크를 찾아서 /outputs에 파일로 저장해줘
/files
/read <files에 표시된 실제 경로>
최근 기준도 검색해서 고객 답변 초안 만들어줘
이거 발송해줘
/approve <출력된 approval_id>
```

사용 가능한 명령:

- `/attach <파일경로>`: `.md`/`.txt` 파일 첨부. agent workspace의 `/inputs/<파일명>`으로 등록됩니다.
- `/files`: 현재 thread workspace 파일 목록 확인.
- `/read <경로>`: workspace 파일 내용 확인. 반드시 `/files`에 표시된 경로를 사용하세요.
- `/approve <approval_id>`: 발송 등 승인 필요 작업 승인.
- `/model`: 현재 model provider/name 확인.
- `/help`, `/exit`

고정 시나리오 smoke demo가 필요하면 다음을 사용할 수 있습니다.

```bash
./.venv/bin/python tests/cli.py --approve
```

## 4. API 직접 호출 예시

```bash
# Thread 생성
curl -s -X POST http://127.0.0.1:8000/threads \
  -H 'Content-Type: application/json' \
  -d '{"title":"policy review"}'

# 파일 첨부
curl -s -X POST http://127.0.0.1:8000/threads/{thread_id}/attachments \
  -F file=@examples/data/sample_policy.md

# 메시지 전송
curl -s -X POST http://127.0.0.1:8000/threads/{thread_id}/messages \
  -H 'Content-Type: application/json' \
  -d '{"content":"이 문서를 요약하고 리스크와 고객 답변 초안을 만들어줘"}'

# workspace 확인
curl -s http://127.0.0.1:8000/threads/{thread_id}/workspace
curl -s 'http://127.0.0.1:8000/threads/{thread_id}/workspace/read?path=/outputs/summary.md'

# approval 결정
curl -s -X POST http://127.0.0.1:8000/approvals/{approval_id}/decision \
  -H 'Content-Type: application/json' \
  -d '{"approved":true}'
```

## 5. 로컬 점검과 테스트

OpenAPI schema 확인:

```bash
./.venv/bin/python - <<'PY'
from sample_agents.app import create_app
from sample_agents.config import Settings
print(create_app(Settings(model_provider="openai", model_name="gpt-test", openai_api_key="test-key", database_url="memory")).openapi()["info"])
PY
```

테스트 실행:

```bash
./.venv/bin/python -m pip install -e ".[test]"
./.venv/bin/python -m pytest -q
```

## 6. 자주 만난 문제와 해결

### venv가 켜져 있는데 시스템 Python에 설치됨

증상:

```text
python: aliased to python3
/usr/local/opt/python@3.11/bin/python3.11
Cannot uninstall cffi ... installed by brew
```

해결:

```bash
unalias python 2>/dev/null || true
./.venv/bin/python -m pip install -U pip
./.venv/bin/python -m pip install -e ".[openai,test]"
```

### OpenAI extra 미설치

증상:

```text
Provider 'openai' requires optional LangChain dependencies
```

해결:

```bash
./.venv/bin/python -m pip install -e ".[openai]"
```

### SSL 인증서 오류

증상:

```text
CERTIFICATE_VERIFY_FAILED
```

해결:

```bash
./.venv/bin/python -m pip install -U certifi
export SSL_CERT_FILE="$(./.venv/bin/python -c 'import certifi; print(certifi.where())')"
export REQUESTS_CA_BUNDLE="$SSL_CERT_FILE"
```

위 설정 후 `/v1/models` 확인 명령이 `200`을 반환해야 합니다.

### OpenAI quota 오류

증상:

```text
429 insufficient_quota
```

해결:

- OpenAI Dashboard에서 API key가 속한 Project 확인
- Billing, credit, monthly budget, usage limit 확인
- 필요하면 billing이 활성화된 다른 Project의 key 사용

### `/read /outputs/summary.md`가 404

실제 LLM은 항상 같은 파일명을 생성한다고 보장하지 않습니다. 먼저 `/files`로 생성된 경로를 확인하고, 표시된 경로를 그대로 `/read`에 넣으세요.

## 7. 확장 포인트

- `integrations/models.py`: OpenAI/Ollama model provider 교체 지점
- `integrations/search_providers.py`: Mock/Web/RAG/MCP 검색 provider 교체 지점
- `persistence/repositories.py`: SQLite에서 PostgreSQL 등으로 바꾸는 repository interface
- `storage/base.py`: local storage에서 S3/GCS로 바꾸는 storage interface
- `services/agent_service.py`: DeepAgents filesystem state, search tool, approval 생성 흐름

## 8. MVP 단순화 범위

- 첨부 파일은 `.md`, `.txt`만 지원합니다.
- 검색 provider는 mock 구현만 포함합니다.
- 실제 발송은 mock tool로 처리합니다.
- 인증/권한/streaming UI/observability/cost dashboard는 production 확장 대상입니다.
