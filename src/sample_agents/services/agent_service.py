from __future__ import annotations

from dataclasses import replace

from sample_agents.agents.factory import DeepAgentFactory
from sample_agents.config import Settings
from sample_agents.domain.models import AgentResponse, AgentRun, ApprovalRequest, RunStatus, ToolCall, new_id, utc_now
from sample_agents.integrations.models import model_info
from sample_agents.integrations.search_providers import SearchProvider
from sample_agents.persistence.repositories import ConversationRepository
from sample_agents.services.workspace import AgentWorkspace, WorkspaceRegistry


class AgentService:
    def __init__(
        self,
        settings: Settings,
        repository: ConversationRepository,
        workspaces: WorkspaceRegistry,
        search_provider: SearchProvider,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.workspaces = workspaces
        self.search_provider = search_provider

    def run(self, thread_id: str, triggering_message_id: str, user_content: str) -> AgentResponse:
        info = model_info(self.settings)
        run = AgentRun(
            id=new_id("run"),
            thread_id=thread_id,
            triggering_message_id=triggering_message_id,
            status=RunStatus.STARTED,
            model_provider=info.provider,
            model_name=info.name,
        )
        self.repository.save_agent_run(run)
        workspace = self.workspaces.for_thread(thread_id)
        try:
            if self.settings.model_provider == "fake":
                response = self._run_fake_document_agent(thread_id, run.id, user_content, workspace)
            else:
                response = self._run_deep_agent(thread_id, run.id, user_content, workspace)
        except Exception as exc:
            self.repository.update_agent_run(
                replace(run, status=RunStatus.FAILED, error_message=str(exc), finished_at=utc_now())
            )
            raise
        self.repository.update_agent_run(replace(run, status=RunStatus.SUCCEEDED, finished_at=utc_now()))
        return response

    def _run_deep_agent(self, thread_id: str, run_id: str, user_content: str, workspace: AgentWorkspace) -> AgentResponse:
        initial_files = self._workspace_files(workspace)
        input_paths = [path for path in initial_files if path.startswith("/inputs/")]
        prompt = (
            f"User request: {user_content}\n\n"
            f"Workspace input files available to read_file: {', '.join(input_paths) or '(no attached files)'}\n\n"
            "Read attached files from /inputs before making document-grounded claims. "
            "Use search_reference for 검색/research/recent 기준 requests and write useful artifacts under /outputs. "
            "If the user asks to send/발송, draft the message but wait for human approval."
        )
        agent = DeepAgentFactory(self.settings).create(tools=self._deep_agent_tools(run_id, user_content, workspace))
        result = agent.invoke(
            {"messages": [{"role": "user", "content": prompt}], "files": self._deepagents_files(initial_files)},
            config={"configurable": {"thread_id": thread_id}},
        )
        returned_files = self._extract_files_state(result)
        generated_files = self._persist_returned_files(workspace, initial_files, returned_files)
        generated_files = self._merge_generated_files(
            generated_files,
            [path for path in workspace.list_paths() if path not in initial_files and not path.startswith("/inputs/")],
        )
        content = self._extract_agent_text(result)
        pending = self._maybe_create_send_approval(thread_id, run_id, user_content, content, workspace)
        return AgentResponse(
            content=self._append_approval_notice(content, pending),
            plan=["deep agents 실행"],
            generated_files=generated_files,
            pending_approval=pending,
        )

    def _deep_agent_tools(self, run_id: str, user_content: str, workspace: AgentWorkspace) -> list[object]:
        def search_reference(query: str) -> str:
            """Search reference guidance for current, recent, or external policy context."""
            results = self.search_provider.search(query or user_content)
            research = "\n".join(f"- {result.title}: {result.snippet} ({result.source})" for result in results)
            workspace.write("/research/search_results.md", f"# Search Results\n\n{research}\n")
            self.repository.save_tool_call(
                ToolCall(
                    id=new_id("tool"),
                    agent_run_id=run_id,
                    tool_name="search_reference",
                    input_summary=(query or user_content)[:200],
                    output_summary=f"{len(results)} results",
                    status=RunStatus.SUCCEEDED,
                )
            )
            return research

        return [search_reference]

    def _workspace_files(self, workspace: AgentWorkspace) -> dict[str, str]:
        return {path: workspace.read(path) or "" for path in workspace.list_paths()}

    def _deepagents_files(self, files: dict[str, str]) -> dict[str, dict[str, str]]:
        return {path: {"content": content} for path, content in files.items()}

    def _extract_files_state(self, result: object) -> dict[str, str]:
        if not isinstance(result, dict):
            return {}
        files = result.get("files")
        if not isinstance(files, dict):
            return {}
        normalized: dict[str, str] = {}
        for raw_path, raw_content in files.items():
            path = str(raw_path).strip()
            if not path:
                continue
            if not path.startswith("/"):
                path = f"/{path}"
            if isinstance(raw_content, dict) and "content" in raw_content:
                content = raw_content["content"]
            else:
                content = raw_content
            normalized[path] = content if isinstance(content, str) else str(content)
        return normalized

    def _persist_returned_files(
        self,
        workspace: AgentWorkspace,
        initial_files: dict[str, str],
        returned_files: dict[str, str],
    ) -> list[str]:
        generated: list[str] = []
        for path, content in sorted(returned_files.items()):
            workspace.write(path, content)
            if path.startswith("/inputs/"):
                continue
            if initial_files.get(path) != content:
                generated.append(path)
        return generated

    def _merge_generated_files(self, first: list[str], second: list[str]) -> list[str]:
        merged: list[str] = []
        for path in [*first, *second]:
            if path not in merged:
                merged.append(path)
        return merged

    def _maybe_create_send_approval(
        self,
        thread_id: str,
        run_id: str,
        user_content: str,
        content: str,
        workspace: AgentWorkspace,
    ) -> ApprovalRequest | None:
        if not any(keyword in user_content.lower() for keyword in ["발송", "send"]):
            return None
        preview = workspace.read("/outputs/customer_reply.md") or content
        pending = ApprovalRequest(
            id=new_id("approval"),
            thread_id=thread_id,
            agent_run_id=run_id,
            requested_action="send_customer_reply",
            preview=preview,
        )
        self.repository.save_approval(pending)
        return pending

    def _append_approval_notice(self, content: str, pending: ApprovalRequest | None) -> str:
        if pending is None:
            return content
        return f"{content}\n\n승인이 필요한 작업이 있습니다: approval_id={pending.id}, action={pending.requested_action}"

    def _extract_agent_text(self, result: object) -> str:
        if isinstance(result, dict) and "messages" in result and result["messages"]:
            last = result["messages"][-1]
            content = getattr(last, "content", None)
            if content is not None:
                return str(content)
            if isinstance(last, dict):
                return str(last.get("content", last))
        return str(result)

    def _run_fake_document_agent(
        self,
        thread_id: str,
        run_id: str,
        user_content: str,
        workspace: AgentWorkspace,
    ) -> AgentResponse:
        lower = user_content.lower()
        plan = ["첨부 문서 확인", "핵심 내용 요약", "리스크 검토", "필요한 산출물 작성"]
        input_paths = [path for path in workspace.list_paths() if path.startswith("/inputs/")]
        document_text = "\n\n".join(workspace.read(path) or "" for path in input_paths).strip()
        if not document_text:
            content = (
                "아직 첨부된 문서가 없습니다. `/attach` 또는 attachment API로 .md/.txt 파일을 추가하면 "
                "문서 요약, 리스크 분석, 고객 답변 초안을 도와드릴 수 있습니다."
            )
            return AgentResponse(content=content, plan=["일반 대화 응답"])

        summary = self._summarize(document_text)
        risks = self._risks(document_text)
        generated = []
        workspace.write("/work/notes.md", f"# Working Notes\n\n{summary}\n")
        workspace.write("/outputs/summary.md", f"# Summary\n\n{summary}\n")
        workspace.write("/outputs/risks.md", f"# Risks\n\n{risks}\n")
        generated.extend(["/work/notes.md", "/outputs/summary.md", "/outputs/risks.md"])

        if any(keyword in lower for keyword in ["검색", "research", "최근", "기준", "rag"]):
            results = self.search_provider.search(user_content)
            research = "\n".join(f"- {result.title}: {result.snippet} ({result.source})" for result in results)
            workspace.write("/research/search_results.md", f"# Search Results\n\n{research}\n")
            self.repository.save_tool_call(
                ToolCall(
                    id=new_id("tool"),
                    agent_run_id=run_id,
                    tool_name="search_reference",
                    input_summary=user_content[:200],
                    output_summary=f"{len(results)} mock results",
                    status=RunStatus.SUCCEEDED,
                )
            )
            generated.append("/research/search_results.md")

        customer_reply = self._customer_reply(summary, risks)
        if any(keyword in lower for keyword in ["고객", "답변", "reply", "발송", "send"]):
            workspace.write("/outputs/customer_reply.md", customer_reply)
            generated.append("/outputs/customer_reply.md")

        pending = None
        if any(keyword in lower for keyword in ["발송", "send"]):
            pending = ApprovalRequest(
                id=new_id("approval"),
                thread_id=thread_id,
                agent_run_id=run_id,
                requested_action="send_customer_reply",
                preview=customer_reply,
            )
            self.repository.save_approval(pending)

        content = self._compose_answer(summary, risks, generated, pending)
        return AgentResponse(content=content, generated_files=generated, pending_approval=pending, plan=plan)

    def _summarize(self, text: str) -> str:
        lines = [line.strip("#- *\t ") for line in text.splitlines() if line.strip()]
        selected = lines[:5]
        return "\n".join(f"- {line}" for line in selected) if selected else "- 요약할 텍스트가 없습니다."

    def _risks(self, text: str) -> str:
        candidates = []
        for marker in ["보관", "개인정보", "제3자", "동의", "환불", "해지", "책임", "제한"]:
            if marker in text:
                candidates.append(f"- `{marker}` 관련 조항은 근거, 범위, 고객 고지가 명확한지 확인이 필요합니다.")
        return "\n".join(candidates[:6]) if candidates else "- 명시적인 고위험 키워드는 적지만, 원문 근거 확인은 필요합니다."

    def _customer_reply(self, summary: str, risks: str) -> str:
        return (
            "# Customer Reply Draft\n\n"
            "고객님 안녕하세요. 첨부 문서를 기준으로 확인한 주요 내용은 다음과 같습니다.\n\n"
            f"## 핵심 요약\n{summary}\n\n"
            f"## 확인 필요 사항\n{risks}\n\n"
            "위 내용은 첨부 문서 기준의 검토 초안이며, 최종 안내 전 담당자 확인을 권장드립니다.\n"
        )

    def _compose_answer(
        self,
        summary: str,
        risks: str,
        generated: list[str],
        pending: ApprovalRequest | None,
    ) -> str:
        files = "\n".join(f"- {path}" for path in generated)
        approval = ""
        if pending is not None:
            approval = f"\n\n승인이 필요한 작업이 있습니다: approval_id={pending.id}, action={pending.requested_action}"
        return f"작업 계획에 따라 문서를 검토했습니다.\n\n요약:\n{summary}\n\n리스크:\n{risks}\n\n생성된 파일:\n{files}{approval}"
