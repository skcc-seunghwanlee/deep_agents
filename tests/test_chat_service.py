from sample_agents.agents.subagents import DOCUMENT_READER, RISK_REVIEWER
import pytest
from sample_agents.config import Settings
from sample_agents.integrations.search_providers import MockSearchProvider
from sample_agents.persistence.memory import InMemoryConversationRepository
from sample_agents.services.agent_service import AgentService
from sample_agents.services.attachment_service import AttachmentService
from sample_agents.services.chat_service import ChatService
from sample_agents.services.workspace import WorkspaceRegistry
from sample_agents.storage.local import LocalFileStorage


def test_chat_service_generates_workspace_files(tmp_path):
    settings = Settings(model_provider="fake", model_name="fake")
    repo = InMemoryConversationRepository()
    workspaces = WorkspaceRegistry()
    thread = repo.create_thread()
    AttachmentService(repo, LocalFileStorage(tmp_path), workspaces).attach_bytes(
        thread.id,
        "policy.md",
        "# 정책\n개인정보 보관 기간과 제3자 제공을 안내합니다.".encode(),
    )
    chat = ChatService(repo, AgentService(settings, repo, workspaces, MockSearchProvider()))

    message, response = chat.handle_message(thread.id, "요약하고 리스크와 고객 답변 초안을 만들어줘")

    assert message.role.value == "assistant"
    assert "/outputs/summary.md" in response.generated_files
    assert "/outputs/customer_reply.md" in response.generated_files
    assert workspaces.for_thread(thread.id).read("/outputs/risks.md") is not None
    assert len(repo.list_messages(thread.id)) == 2


def test_agent_run_marks_failed_on_exception(tmp_path, monkeypatch):
    settings = Settings(model_provider="fake", model_name="fake")
    repo = InMemoryConversationRepository()
    workspaces = WorkspaceRegistry()
    thread = repo.create_thread()
    AttachmentService(repo, LocalFileStorage(tmp_path), workspaces).attach_bytes(
        thread.id,
        "policy.md",
        "# 정책\n개인정보 보관 기간".encode(),
    )
    agent = AgentService(settings, repo, workspaces, MockSearchProvider())

    def _boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(agent, "_run_fake_document_agent", _boom)

    with pytest.raises(RuntimeError, match="boom"):
        agent.run(thread.id, "msg_trigger", "요약해줘")

    last_run = list(repo.runs.values())[-1]
    assert last_run.status.value == "failed"
    assert last_run.error_message == "boom"
    assert last_run.finished_at is not None


def test_subagents_include_system_prompt():
    assert DOCUMENT_READER["system_prompt"]
    assert RISK_REVIEWER["system_prompt"]


def test_deep_agent_seeds_and_persists_files_state(tmp_path, monkeypatch):
    settings = Settings(model_provider="openai", model_name="gpt-test", openai_api_key="test-key")
    repo = InMemoryConversationRepository()
    workspaces = WorkspaceRegistry()
    thread = repo.create_thread()
    AttachmentService(repo, LocalFileStorage(tmp_path), workspaces).attach_bytes(
        thread.id,
        "policy.md",
        "# 정책\n개인정보 보관 기간".encode(),
    )
    captured = {}

    class FakeDeepAgent:
        def invoke(self, payload, config):
            captured["payload"] = payload
            captured["config"] = config
            assert payload["files"]["/inputs/policy.md"] == {"content": "# 정책\n개인정보 보관 기간"}
            return {
                "messages": [{"role": "assistant", "content": "검토 완료"}],
                "files": {
                    "/inputs/policy.md": payload["files"]["/inputs/policy.md"],
                    "/outputs/summary.md": {"content": "# Summary\n\n- 개인정보 보관 기간"},
                    "outputs/risks.md": {"content": "# Risks\n\n- 보관 기간 확인 필요"},
                },
            }

    class FakeDeepAgentFactory:
        def __init__(self, settings):
            self.settings = settings

        def create(self, tools=None):
            return FakeDeepAgent()

    monkeypatch.setattr("sample_agents.services.agent_service.DeepAgentFactory", FakeDeepAgentFactory)
    chat = ChatService(repo, AgentService(settings, repo, workspaces, MockSearchProvider()))

    message, response = chat.handle_message(thread.id, "첨부 문서 검토해줘")

    assert captured["config"] == {"configurable": {"thread_id": thread.id}}
    assert message.content == "검토 완료"
    assert response.generated_files == ["/outputs/risks.md", "/outputs/summary.md"]
    workspace = workspaces.for_thread(thread.id)
    assert workspace.read("/outputs/summary.md") == "# Summary\n\n- 개인정보 보관 기간"
    assert workspace.read("/outputs/risks.md") == "# Risks\n\n- 보관 기간 확인 필요"
