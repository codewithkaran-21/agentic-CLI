import os
from pathlib import Path
from typing import Any
from hooks.hooks_system import HookSystem
from saftey.approval import ApprovalContext, ApprovalDecision, ApprovalManager
from tool.subagents import SubagentTool, get_default_subagent_definitions
from config.config import Config
from tool.base import Tool, ToolInvocation, ToolResult 
import logging
from tool.builtin import get_all_builtin_tools
from saftey.redactor import SecretRedactor

logger = logging.getLogger(__name__)


class ToolRegistry:
    def __init__(self , config : Config):
        self._tools : dict[str, Tool] = {}
        self._mcp_tools : dict[str, Tool] = {}
        self.config = config
        environment = dict(os.environ)
        environment.update(config.shell_environment.set_vars)
        self._redactor = SecretRedactor(
            environment=environment,
            minimum_length=config.security.redact_min_length,
            redact_environment=config.security.redact_sensitive_environment,
        )

    @property
    def connected_mcp_servers(self) -> list[Tool]:
        return list(self._mcp_tools.values())

    def register(self , tool : Tool) -> None:
        if tool.name in self._tools:
            logging.warning(f"Overwritng existing tool {tool.name}")

        self._tools[tool.name] = tool

        logger.debug(f"Registered Tool {tool.name}")

    def register_mcp_tool(self , tool : Tool) -> None:
        self._mcp_tools[tool.name] = tool
        logger.debug(f"Registered MCP Tool: {tool.name}")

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
            return self._mcp_tools[name]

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


    async def invoke(self , name : str , params: dict[str , Any] , cwd  : Path, hook_system : HookSystem , approval_manager : ApprovalManager | None = None) -> ToolResult:
        tool = self.get(name)
        if tool is None:
            result = ToolResult.error_result(
                f"Unknown tool: {name}",
                metadata={
                    "tool_name": name
                }
            )

            return await self._finish_result(name, params, result, hook_system)

        validation_errors = tool.validate_params(params)
        if validation_errors:
            result = ToolResult.error_result(
                f"Invalid Parameters: {'; '.join(validation_errors)}",
                metadata = {
                    "tool_name":name,
                    "validation_errors" : validation_errors
                }
            )
            return await self._finish_result(name, params, result, hook_system)
        await hook_system.trigger_before_tool(name , params)
        invocation = ToolInvocation(
            params=params,
            cwd=cwd
        )

        if approval_manager:
            try:
                confirmation = await tool.get_confirmation(invocation)
            except ValueError as e:
                result = ToolResult.error_result(str(e))
                return await self._finish_result(name, params, result, hook_system)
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
                    result = ToolResult.error_result(f"Operation rejected by saftey policy") 
                    return await self._finish_result(name, params, result, hook_system)

                elif decision == ApprovalDecision.NEEDS_CONFIRMATION:
                    confirmation_res = await approval_manager.request_confirmation(confirmation)

                    if not confirmation_res.approved:
                        error_msg = "User rejected the operation"
                        if confirmation_res.reason:
                            error_msg = f"User rejected the operation. Feedback: {confirmation_res.reason}"
                        result = ToolResult.error_result(error_msg)
                        return await self._finish_result(name, params, result, hook_system)

        try:
            result = await tool.execute(invocation)

        except Exception as e:
            logger.exception(f"Tool {name} raied unexpected error")
            result = ToolResult.error_result(
                f"internal Server Error : {str(e)}",
                metadata={
                    "tool_name":name,

                }
            )
        return await self._finish_result(name, params, result, hook_system)

    async def _finish_result(
        self,
        name: str,
        params: dict[str, Any],
        result: ToolResult,
        hook_system: HookSystem,
    ) -> ToolResult:
        result = self._redactor.scrub_result(result)
        await hook_system.trigger_after_tool(name, params, result)
        return result

    def scrub_message_history(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int]:
        return self._redactor.scrub_message_history(messages)


def create_default_registry(config:Config) -> ToolRegistry:
    registry = ToolRegistry(config)
    for tool_class in get_all_builtin_tools():
        registry.register(tool_class(config))
    for subagent_def in get_default_subagent_definitions():
        registry.register(SubagentTool(config,subagent_def))
    return registry
