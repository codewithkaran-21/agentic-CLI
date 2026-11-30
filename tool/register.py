from pathlib import Path
from typing import Any
from saftey.approval import ApprovalContext, ApprovalDecision, ApprovalManager
from tool.subagents import SubagentTool, get_default_subagent_definitions
from config.config import Config
from tool.base import Tool, ToolInvocation, ToolResult 
import logging
from tool.builtin import get_all_builtin_tools

logger = logging.getLogger(__name__)


class ToolRegistry:
    def __init__(self , config : Config):
        self._tools : dict[str, Tool] = {}
        self._mcp_tools : dict[str, Tool] = {}
        self.config = config

    def register(self , tool : Tool) -> None:
        if tool.name in self._tools:
            logging.warning(f"Overwritng existing tool {tool.name}")

        self._tools[tool.name] = tool

        logger.debug(f"Registered Tool {tool.name}")

    def register_mcp_tools(self , name : str , tool : Tool) -> None:
        self._mcp_tools[tool.name] = tool
        logger.debug(f"Registered MCP Tool: {tool.name}")

    def unregister_tool(self,name :str) -> bool:
        if name in self._tools:
            del self._tools[name]

            return True
        return False

    def get(self, name :str) -> Tool | None:
        if name in self._tools:
            return self._tools[name]

        elif name in self._mcp_tools:
            return self._tools[name]

        return None

    def get_tools(self) -> list[Tool]:
        tools : list[Tool] = []
        for tool in self._tools.values():
            tools.append(tool)

        for mcp_tool in self._mcp_tools.values():
            tools.append(mcp_tool)

        if self.config.allowed_tools:
            allowed_set = set(self.config.allowed_tools)
            tools = [t for t in tools if t.name in allowed_set]
            
        return tools

    def get_schema(self) -> list[dict[str,Any]]:
        return [tool.to_openai_schema() for tool in self.get_tools()]


    async def invoke(self , name : str , params: dict[str , Any] , cwd  : Path, approval_manager : ApprovalManager | None = None) -> ToolResult:
        tool = self.get(name)
        if tool is None:
            return ToolResult.error_result(
                f"Unknown tool: {name}",
                metadata={
                    {"tool name":name}
                }
            )

        validation_errors = tool.validate_params(params)
        if validation_errors:
            return ToolResult.error_result(
                f"Invalid Paramaters: (';'.join{validation_errors})",
                metadata = {
                    "tool_name":name,
                    "validation_errors" : validation_errors
                }
            )

        invocation = ToolInvocation(
            params=params,
            cwd=cwd
        )

        if approval_manager:
            confirmation = await tool.get_confirmation()
            if confirmation:
                context = ApprovalContext(
                    tool_name=name,
                    params = params,
                    is_mutating=tool.is_mutating(params),
                    affected_paths=confirmation.affected_paths,
                    command=confirmation.command,
                    is_dangerous=confirmation.is_dangerous
                )

                decision = await approval_manager.check_approval(context)
                if decision == ApprovalDecision.REJECTED:
                    return ToolResult.error_result(f"Operation rejected by saftey policy") 

                elif decision == ApprovalDecision.NEEDS_CONFIRMATION:
                    approved = await approval_manager.request_confirmation(confirmation)

                    if not approved:
                        return ToolResult.error_result("User rejetced the operation")

        try:
            result = await tool.execute(invocation)

        except Exception as e:
            logger.exception(f"Tool {name} raied unexpected error")
            return ToolResult.error_result(
                f"internal Server Error : {str(e)}",
                metadata={
                    "tool_name":name,

                }
            )
        return result

def create_default_registry(config:Config) -> ToolRegistry:
    registry = ToolRegistry(config)
    for tool_class in get_all_builtin_tools():
        registry.register(tool_class(config))
    for subagent_def in get_default_subagent_definitions():
        registry.register(SubagentTool(config,subagent_def))
    return registry
