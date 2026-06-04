import importlib.util

import pytest

fastapi = pytest.importorskip("fastapi")
if importlib.util.find_spec("httpx") is None:
    pytest.skip("fastapi TestClient requires httpx", allow_module_level=True)
from fastapi.testclient import TestClient

from sample_agents.app import create_app
from sample_agents.config import Settings


def _settings(tmp_path, database_url="memory"):
    return Settings(
        model_provider="openai",
        model_name="gpt-test",
        openai_api_key="test-key",
        database_url=database_url,
        local_storage_dir=tmp_path,
    )


class StubDeepAgentFactory:
    def __init__(self, settings, agent):
        self.settings = settings
        self.agent = agent

    def create(self, tools=None):
        if hasattr(self.agent, "tools"):
            self.agent.tools = tools or []
        return self.agent


class DocumentReviewStubAgent:
    tools = []

    def invoke(self, payload, config):
        files = {
            **payload["files"],
            "/outputs/summary.md": {"content": "# Summary\n\n- 개인정보 보관 기간"},
            "/outputs/risks.md": {"content": "# Risks\n\n- 제3자 제공 고지 확인"},
            "/outputs/customer_reply.md": {"content": "고객님 안녕하세요. 확인 결과를 안내드립니다."},
        }
        if self.tools:
            self.tools[0]("개인정보 최신 기준")
        return {
            "messages": [{"role": "assistant", "content": "문서 검토와 고객 답변 초안을 작성했습니다."}],
            "files": files,
        }


def _patch_deep_agent(monkeypatch, agent=None):
    agent = agent or DocumentReviewStubAgent()
    monkeypatch.setattr(
        "sample_agents.services.agent_service.DeepAgentFactory",
        lambda settings: StubDeepAgentFactory(settings, agent),
    )


def test_fastapi_document_review_flow(tmp_path, monkeypatch):
    _patch_deep_agent(monkeypatch)
    app = create_app(_settings(tmp_path))
    client = TestClient(app)

    created = client.post("/threads", json={"title": "demo"})
    assert created.status_code == 200
    thread_id = created.json()["id"]

    uploaded = client.post(
        f"/threads/{thread_id}/attachments",
        files={"file": ("policy.md", "# Policy\n 개인정보 보관 기간과 제3자 제공 안내".encode(), "text/markdown")},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()["agent_file_path"] == "/inputs/policy.md"

    reply = client.post(
        f"/threads/{thread_id}/messages",
        json={"content": "검색해서 리스크 찾고 고객 답변 발송 준비해줘"},
    )
    assert reply.status_code == 200
    body = reply.json()
    assert "/research/search_results.md" in body["generated_files"]
    assert body["pending_approval"]["requested_action"] == "send_customer_reply"

    workspace = client.get(f"/threads/{thread_id}/workspace")
    assert workspace.status_code == 200
    assert "/outputs/customer_reply.md" in workspace.json()["files"]

    approval_id = body["pending_approval"]["id"]
    decision = client.post(f"/approvals/{approval_id}/decision", json={"approved": True})
    assert decision.status_code == 200
    assert "Mock send completed" in decision.json()["result"]


def test_fastapi_rehydrates_inputs_after_restart(tmp_path, monkeypatch):
    _patch_deep_agent(monkeypatch)
    settings = _settings(tmp_path / "storage", database_url=f"sqlite:///{tmp_path / 'demo.db'}")
    first_client = TestClient(create_app(settings))
    created = first_client.post("/threads", json={"title": "restart demo"})
    assert created.status_code == 200
    thread_id = created.json()["id"]
    uploaded = first_client.post(
        f"/threads/{thread_id}/attachments",
        files={"file": ("a.md", "# 정책\n개인정보 보관 안내".encode(), "text/markdown")},
    )
    assert uploaded.status_code == 200

    restarted_client = TestClient(create_app(settings))
    workspace = restarted_client.get(f"/threads/{thread_id}/workspace")
    assert workspace.status_code == 200
    assert "/inputs/a.md" in workspace.json()["files"]

    reply = restarted_client.post(f"/threads/{thread_id}/messages", json={"content": "첨부 문서 요약해줘"})
    assert reply.status_code == 200
    body = reply.json()
    assert "아직 첨부된 문서가 없습니다" not in body["message"]["content"]
    assert "/outputs/summary.md" in body["generated_files"]


def test_send_message_invalid_thread_does_not_create_workspace(tmp_path):
    app = create_app(_settings(tmp_path))
    client = TestClient(app)

    response = client.post("/threads/thread_missing/messages", json={"content": "안녕"})

    assert response.status_code == 404
    assert app.state.container.workspaces._workspaces == {}


def test_send_message_model_connection_error_returns_502(tmp_path):
    app = create_app(_settings(tmp_path))
    client = TestClient(app)

    created = client.post("/threads", json={"title": "demo"})
    thread_id = created.json()["id"]

    def _boom(*args, **kwargs):
        raise RuntimeError("openai.APIConnectionError: Connection error. CERTIFICATE_VERIFY_FAILED")

    app.state.container.chat_service.handle_message = _boom

    res = client.post(f"/threads/{thread_id}/messages", json={"content": "안녕"})

    assert res.status_code == 502
    assert "연결에 실패" in res.json()["detail"]


def test_send_message_non_runtime_model_connection_error_returns_502(tmp_path):
    app = create_app(_settings(tmp_path))
    client = TestClient(app)

    created = client.post("/threads", json={"title": "demo"})
    thread_id = created.json()["id"]

    class APIConnectionError(Exception):
        pass

    APIConnectionError.__module__ = "openai"

    def _boom(*args, **kwargs):
        raise APIConnectionError("Connection error.")

    app.state.container.chat_service.handle_message = _boom

    res = client.post(f"/threads/{thread_id}/messages", json={"content": "안녕"})

    assert res.status_code == 502
    assert "모델 제공자" in res.json()["detail"]


def test_send_message_model_quota_error_returns_429(tmp_path):
    app = create_app(_settings(tmp_path))
    client = TestClient(app)

    created = client.post("/threads", json={"title": "demo"})
    thread_id = created.json()["id"]

    class RateLimitError(Exception):
        pass

    RateLimitError.__module__ = "openai"

    def _boom(*args, **kwargs):
        raise RateLimitError("Error code: 429 - insufficient_quota: You exceeded your current quota")

    app.state.container.chat_service.handle_message = _boom

    res = client.post(f"/threads/{thread_id}/messages", json={"content": "안녕"})

    assert res.status_code == 429
    assert "할당량" in res.json()["detail"]


def test_send_message_blank_content_returns_400(tmp_path):
    app = create_app(_settings(tmp_path))
    client = TestClient(app)

    created = client.post("/threads", json={"title": "demo"})
    thread_id = created.json()["id"]

    res = client.post(f"/threads/{thread_id}/messages", json={"content": "   "})

    assert res.status_code == 400
    assert "비어" in res.json()["detail"]
