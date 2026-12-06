from datetime import datetime
import json
from typing import Any
import uuid
from client.llm_client import LLMClient
from config.config import Config
from config.loader import get_data_dir
from context.compaction import ChatCompactor
from context.loop_detector import LoopDetector
from context.manager import ContextManager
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
        self.context_manager = ContextManager(
            config = self.config,
            user_memory=self._load_memory(),
            tools = self.tool_registry.get_tools()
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


    

