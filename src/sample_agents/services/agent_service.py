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
