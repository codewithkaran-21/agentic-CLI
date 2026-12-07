import copy
from datetime import datetime
import json
from typing import Any
import uuid
from agent.checkpoints import ShadowGitManager
from agent.presistence import SessionSnapshot
from client.llm_client import LLMClient
from client.response import TokenUsage
from config.config import Config
from config.loader import get_data_dir
from context.compaction import ChatCompactor
from context.loop_detector import LoopDetector
from context.manager import ContextManager
from context.repo_map import RepoMapGenerator
from hooks.hooks_system import HookSystem
from saftey.approval import ApprovalManager
from tool.discovery import ToolDiscoveryManager
from tool.mcp.mcp_manager import MCPManager
from tool.register import ToolRegistry, create_default_registry


class Session:
    def __init__(self, config : Config):
        self.config = config
        self.client = LLMClient(config=config)
        self.tool_registry = create_default_registry(config)
        self.context_manager : ContextManager | None = None
        self.discovery_manger = ToolDiscoveryManager(config,registry=self.tool_registry)
        self.mcp_manager = MCPManager(self.config)
        self.chat_compactor = ChatCompactor(self.client)
        self.approval_manager = ApprovalManager(self.config.approval , self.config.cwd)
        self.loop_detector = LoopDetector()
        self.hook_system = HookSystem(config)
        self.checkpoint_manager = ShadowGitManager(self.config.cwd)
        self._undo_stack: list[SessionSnapshot] = []
        self._redo_stack: list[SessionSnapshot] = []
        self.session_id = str(uuid.uuid4())
        self.created_at = datetime.now()
        self.updated_at = datetime.now()

        self.discovery_manger.discover_all()

        self._turn_count = 0

        # 20 turn first session 
        # another session have 10 sessions 
        # come back to first session -> 20 
    @property
    def session_loop_detector(self) -> LoopDetector:
        return self.loop_detector

    @property
    def turn_count(self) -> int:
        return self._turn_count

    @turn_count.setter
    def turn_count(self, value: int) -> None:
        self._turn_count = value

    async def initialize(self) -> None:
        await self.mcp_manager.initialize()
        self.mcp_manager.register_tools(self.tool_registry)
        repo_map = RepoMapGenerator(
            root=self.config.cwd,
            model_name=self.config.model_name,
            token_budget=self.config.repo_map_token_budget,
        ).generate()
        self.context_manager = ContextManager(
            config = self.config,
            user_memory=self._load_memory(),
            tools = self.tool_registry.get_tools(),
            repo_map=repo_map,
        )

    def _load_memory(self) -> str | None:
        data_dir = get_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "user_memory.json"

        if not path.exists():
            return None

        try:
            content = path.read_text(encoding="utf-8")
            data = json.loads(content)
            entries = data.get("entries")
            if not entries:
                return None

            lines = ["User preferences and notes:"]
            for key, value in entries.items():
                lines.append(f"- {key}: {value}")

            return "\n".join(lines)
        except Exception:
            return None

    def create_snapshot(self, git_commit_sha: str | None = None) -> SessionSnapshot:
        messages = copy.deepcopy(self.context_manager.get_messages()) if self.context_manager else []
        usage = self.context_manager.total_usage if self.context_manager else TokenUsage()
        usage_copy = TokenUsage(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            cached_tokens=usage.cached_tokens,
        )
        return SessionSnapshot(
            session_id=self.session_id,
            created_at=self.created_at,
            updated_at=self.updated_at,
            turn_count=self._turn_count,
            messages=messages,
            total_usage=usage_copy,
            git_commit_sha=git_commit_sha,
        )

    def push_undo(self, snapshot: SessionSnapshot) -> None:
        self._undo_stack.append(snapshot)
        self._redo_stack.clear()

    def pop_undo(self) -> SessionSnapshot | None:
        return self._undo_stack.pop() if self._undo_stack else None

    def push_redo(self, snapshot: SessionSnapshot) -> None:
        self._redo_stack.append(snapshot)

    def pop_redo(self) -> SessionSnapshot | None:
        return self._redo_stack.pop() if self._redo_stack else None

    async def restore_snapshot(self, snapshot: SessionSnapshot) -> tuple[bool, str]:
        file_restored = False
        file_msg = "No file snapshot in checkpoint (restored conversation only)"
        if snapshot.git_commit_sha:
            file_restored, file_msg = await self.checkpoint_manager.restore_snapshot(snapshot.git_commit_sha)

        self.session_id = snapshot.session_id
        self.created_at = snapshot.created_at
        self.updated_at = snapshot.updated_at
        self._turn_count = snapshot.turn_count
        self.loop_detector.clear()

        if self.context_manager:
            self.context_manager.clear()
            self.context_manager.total_usage = TokenUsage(
                prompt_tokens=snapshot.total_usage.prompt_tokens,
                completion_tokens=snapshot.total_usage.completion_tokens,
                total_tokens=snapshot.total_usage.total_tokens,
                cached_tokens=snapshot.total_usage.cached_tokens,
            )
            for msg in snapshot.messages:
                role = msg.get("role")
                if role == "system":
                    continue
                elif role == "user":
                    self.context_manager.add_user_message(msg.get("content", ""))
                elif role == "assistant":
                    self.context_manager.add_assistant_message(
                        msg.get("content", ""), msg.get("tool_calls")
                    )
                elif role == "tool":
                    self.context_manager.add_tool_result(
                        msg.get("tool_call_id", ""), msg.get("content", "")
                    )

        return file_restored, file_msg

    def increament_turn(self) -> int:
        self._turn_count += 1
        self.updated_at = datetime.now() 

        return self._turn_count

    def get_stats(self) -> dict[str, Any]:
        return {
            "session_id" : self.session_id,
            "created_at" : self.created_at.isoformat(),
            "turn_count" : self._turn_count,
            "message_count" : self.context_manager.message_count if self.context_manager else 0,
            "token_usage" : self.context_manager.total_usage if self.context_manager else None,
            "tools_count" : len(self.tool_registry.get_tools()),
            "mcp_servers" : len(self.tool_registry.connected_mcp_servers)
        }


    

