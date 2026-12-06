import json

from pydantic import BaseModel, Field
from config.loader import get_data_dir
from tool.base import Tool, ToolInvocation, ToolKind, ToolResult

class MemoryToolSchema(BaseModel):
    action : str = Field(..., description="Action: 'set', 'get', 'delete', 'list', 'clear'")
    key : str | None = Field(None , description = "Memory key (required for 'set', 'get', 'delete'")
    value : str | None = Field(None , description="Value to strore (required for 'set')")

class MemoryTool(Tool):
    name : str = "memory"
    description : str = "Store and retrieve persistent memory. Use this to remember user prefrences, important context or notes." 
    kind = ToolKind.MEMORY
    schema = MemoryToolSchema


    def _load_memory(self) -> dict:
        data_dir = get_data_dir()
        data_dir.mkdir(parents=True,exist_ok=True)
        path = data_dir / "user_memory.json"

        if not path.exists():
            return {"entries":{}}

        try:
            content = path.read_text(encoding="utf-8")
            data = json.loads(content)
            if "entries" not in data:
                data["entries"] = data.pop("enteries", {})
            return data
        
        except Exception:
            return {"entries":{}}

    def _save_memory(self , memory : dict) -> None:
        data_dir = get_data_dir()
        data_dir.mkdir(parents=True, exist_ok=True)
        path = data_dir / "user_memory.json" 

        path.write_text(json.dumps(memory , indent=2 , ensure_ascii=False), encoding="utf-8")

    async def execute(self , invocation :ToolInvocation) -> ToolResult:

        params = MemoryToolSchema(**invocation.params)
        action = params.action.lower()

        if action == "set":
            if not params.key or not params.value:
                return ToolResult.error_result("`key` and `value` are required for 'set' action")

            memory = self._load_memory()
            memory.setdefault("entries", {})[params.key] = params.value

            self._save_memory(memory)

            return ToolResult.success_result(f"Set memory: {params.key}")

        elif action == "get":
            if not params.key:
                return ToolResult.error_result("`key` required for 'get' action")

            memory = self._load_memory()
            if params.key not in memory.get("entries",{}):
                return ToolResult.success_result(
                    f"Memory not found: {params.key}",
                    metadata={
                        "found": False,
                    },
                )
            return ToolResult.success_result(
                f"Memory found: {params.key}: {memory['entries'][params.key]}",
                metadata={
                    "found": True,
                },
            )

        elif action == "delete":
            if not params.key:
                return ToolResult.error_result(
                    "`key` required for 'delete' action"
                )

            memory = self._load_memory()
            if params.key not in memory.get("entries",{}):
                return ToolResult.success_result(f"Memory not found: {params.key}")

            del memory["entries"][params.key]

            self._save_memory(memory)

            return ToolResult.success_result(f"Deleted memory: {params.key}")

        elif action == "list":
            memory = self._load_memory()
            entries = memory.get("entries",{})
            if not entries:
                return ToolResult.success_result(
                    "No memories stored",
                    metadata={
                        "found": False,
                    },
                )

            lines = ["Stored memories:"]
            for key , value in sorted(entries.items()):
                lines.append(f"  {key}: {value}")

            return ToolResult.success_result(
                "\n".join(lines),
                metadata={
                    "found": True,
                },
            )
        elif action == "clear":
            memory = self._load_memory()
            count = len(memory.get("entries",{}))

            memory["entries"] = {}

            self._save_memory(memory)

            return ToolResult.success_result(f"Cleared {count} memory entries")

        else:
            return ToolResult.error_result(f"Unknown action: {params.action}")