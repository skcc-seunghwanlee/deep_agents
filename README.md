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
- fake provider로 키 없이 실행하는 오프라인 데모
- OpenAI/Ollama provider로 실제 LLM을 붙이는 방식
- DeepAgents filesystem state 연동: `/inputs` seed, `/outputs` 저장, `/research` 검색 결과 저장
- 검색 tool(`search_reference`)과 human-in-the-loop approval 흐름
- SQLite/in-memory persistence, local file storage, CLI 데모

## 1. 가장 빠른 실행(fake provider)

OpenAI API key 없이 전체 API/첨부/workspace/approval 흐름을 확인하려면 fake provider를 사용합니다.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
./.venv/bin/python -m pip install -U pip
./.venv/bin/python -m pip install -e ".[test]"
./.venv/bin/python -m uvicorn main:app --reload
```

다른 터미널에서:

```bash
cd /path/to/deep_agents
./.venv/bin/python -m sample_agents.cli_chat
```

CLI에서 아래 순서로 입력합니다.

```text
/attach examples/data/sample_policy.md
이 문서 요약하고 리스크 찾아줘
/files
/read /outputs/summary.md
최근 기준도 검색해서 고객 답변 초안 만들어줘
이거 발송해줘
/approve <출력된 approval_id>
```

> `/read`는 반드시 `/files`에 표시된 실제 경로를 사용하세요. real LLM provider에서는 모델이 항상 `/outputs/summary.md`라는 이름으로 저장한다고 보장하지 않습니다.

## 2. OpenAI provider로 실행

### 2.1 의존성 설치

```bash
python3.11 -m venv .venv
source .venv/bin/activate
unalias python 2>/dev/null || true
./.venv/bin/python -m pip install -U pip
./.venv/bin/python -m pip install -e ".[openai,test]"
./.venv/bin/python -m pip show openai langchain-openai deepagents
```

`pip show`의 `Location`이 반드시 현재 프로젝트의 `.venv/.../site-packages`여야 합니다. macOS/zsh에서 `python` alias가 시스템 Python을 가리키면 `cffi` uninstall 오류가 날 수 있으므로, 설치/실행은 `./.venv/bin/python -m ...` 형식을 권장합니다.

### 2.2 OpenAI 연결 확인

먼저 인증서와 OpenAI API 연결을 확인합니다.

```bash
./.venv/bin/python -m pip install -U certifi
export SSL_CERT_FILE="$(./.venv/bin/python -c 'import certifi; print(certifi.where())')"
export REQUESTS_CA_BUNDLE="$SSL_CERT_FILE"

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

### 2.3 서버 실행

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

## 3. Ollama provider로 실행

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

## 4. CLI 명령어

대화형 CLI는 FastAPI 서버를 HTTP로 호출합니다. 서버가 먼저 떠 있어야 합니다.

```bash
./.venv/bin/python -m sample_agents.cli_chat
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

## 5. API 직접 호출 예시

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

## 6. 로컬 점검과 테스트

OpenAPI schema 확인:

```bash
./.venv/bin/python - <<'PY'
from sample_agents.app import create_app
print(create_app().openapi()["info"])
PY
```

테스트 실행:

```bash
./.venv/bin/python -m pip install -e ".[test]"
./.venv/bin/python -m pytest -q
```

## 7. 자주 만난 문제와 해결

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

### OpenAI 패키지가 없다고 나옴

OpenAI provider는 기본 설치(`pip install -e .`)에 포함되지 않습니다.

```bash
./.venv/bin/python -m pip install -e ".[openai]"
```

### SSL 인증서 오류

```bash
./.venv/bin/python -m pip install -U certifi
export SSL_CERT_FILE="$(./.venv/bin/python -c 'import certifi; print(certifi.where())')"
export REQUESTS_CA_BUNDLE="$SSL_CERT_FILE"
```

서버를 실행하는 터미널에도 같은 export가 필요합니다.

### 429 insufficient_quota

OpenAI 연결과 API key 인증은 됐지만 해당 project/organization의 결제, credit, hard limit, monthly budget 문제가 있는 상태입니다. OpenAI dashboard에서 billing/usage limit을 확인하거나 다른 project key를 사용하세요.

### `/read /outputs/summary.md`가 404

먼저 CLI에서 `/files`를 실행해 실제 생성된 경로를 확인하세요. real LLM은 요청을 잘 따라도 파일명을 다르게 만들 수 있습니다. 필요하면 메시지에 명시적으로 요청하세요.

```text
이 문서 요약을 반드시 /outputs/summary.md 파일로 저장해줘
```

## 8. 확장 포인트

- `sample_agents.app`: FastAPI adapter와 dependency wiring
- `services/`: API, bot, batch worker가 재사용할 application service layer
- `agents/factory.py`: deepagents 생성 책임 중앙화
- `integrations/models.py`: OpenAI/Ollama/Fake model provider 교체 지점
- `integrations/search_providers.py`: Mock/Web/RAG/MCP 검색 provider 교체 지점
- `persistence/`: SQLite/in-memory repository와 DB schema
- `storage/`: local/S3/GCS 등 첨부파일 저장소 교체 지점

## 9. MVP에서 의도적으로 단순화한 것

- 첨부파일은 `.md`, `.txt`만 지원합니다.
- PDF/DOCX/OCR 파싱은 별도 parser 또는 MCP/API tool로 확장합니다.
- 검색은 `MockSearchProvider`가 기본입니다.
- 실제 이메일 발송 대신 `send_customer_reply` mock tool을 사용합니다.
