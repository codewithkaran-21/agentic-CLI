from __future__ import annotations

import json
from pathlib import Path

from config.config import Config, MCPServerConfig
from hooks.hooks_system import HookSystem
from tool.discovery import ToolDiscoveryManager
from tool.mcp.client import MCPClient, MCPSeverStatus, MCPToolInfo
from tool.mcp.mcp_manager import MCPManager
from tool.register import create_default_registry


async def test_file_and_search_tools(tmp_workspace: Path, test_config: Config) -> None:
    reg = create_default_registry(test_config)
    hooks = HookSystem(test_config)

    # write_file + read_file + edit
    res = await reg.invoke(
        "write_file",
        {"path": "pkg/mod.py", "content": "def add(a, b):\n    return a - b\n"},
        tmp_workspace,
        hooks,
    )
    assert res.success

    res = await reg.invoke("read_file", {"path": "pkg/mod.py"}, tmp_workspace, hooks)
    assert res.success and "return a - b" in res.output

    res = await reg.invoke(
        "edit",
        {"path": "pkg/mod.py", "old_string": "return a - b", "new_string": "return a + b"},
        tmp_workspace,
        hooks,
    )
    assert res.success and res.diff is not None

    # list_dir, glob, grep
    res = await reg.invoke("list_dir", {"path": "."}, tmp_workspace, hooks)
    assert res.success and "[DIR] pkg" in res.output

    res = await reg.invoke("glob", {"pattern": "**/*.py"}, tmp_workspace, hooks)
    assert res.success and "mod.py" in res.output

    res = await reg.invoke("grep", {"pattern": r"return a \+ b"}, tmp_workspace, hooks)
    assert res.success and "mod.py" in res.output

    # invalid regex handled gracefully
    res = await reg.invoke("grep", {"pattern": "[unclosed"}, tmp_workspace, hooks)
    assert not res.success


async def test_read_file_rejects_binary_and_handles_empty(tmp_workspace: Path, test_config: Config) -> None:
    reg = create_default_registry(test_config)
    hooks = HookSystem(test_config)

    (tmp_workspace / "empty.txt").write_text("", encoding="utf-8")
    res = await reg.invoke("read_file", {"path": "empty.txt"}, tmp_workspace, hooks)
    assert res.success and "empty" in res.output.lower()

    (tmp_workspace / "data.bin").write_bytes(b"\x00\x01\x02\x03")
    res = await reg.invoke("read_file", {"path": "data.bin"}, tmp_workspace, hooks)
    assert not res.success and "binary" in (res.error or "").lower()


async def test_shell_todos_and_memory_tools(
    tmp_workspace: Path, test_config: Config, data_dir: Path
) -> None:
    reg = create_default_registry(test_config)
    hooks = HookSystem(test_config)

    # Shell success & blocked command
    res = await reg.invoke("shell", {"command": "echo hello_shell"}, tmp_workspace, hooks)
    assert res.success and "hello_shell" in res.output
    assert res.metadata.get("exit_code") == 0

    res = await reg.invoke("shell", {"command": "rm -rf /"}, tmp_workspace, hooks)
    assert not res.success and res.metadata.get("blocked") is True

    # Todos
    res = await reg.invoke("todos", {"action": "list"}, tmp_workspace, hooks)
    assert res.success and "No todos" in res.output

    res = await reg.invoke("todos", {"action": "add", "content": "Ship tests"}, tmp_workspace, hooks)
    assert res.success
    todo_id = res.output.split("[")[1].split("]")[0]

    res = await reg.invoke("todos", {"action": "complete", "id": todo_id}, tmp_workspace, hooks)
    assert res.success

    # Memory (including legacy 'enteries' migration)
    mem_file = data_dir / "user_memory.json"
    mem_file.write_text(json.dumps({"enteries": {"legacy": "yes"}}), encoding="utf-8")

    res = await reg.invoke("memory", {"action": "get", "key": "legacy"}, tmp_workspace, hooks)
    assert res.success and "yes" in res.output

    res = await reg.invoke("memory", {"action": "set", "key": "lang", "value": "python"}, tmp_workspace, hooks)
    assert res.success

    res = await reg.invoke("memory", {"action": "list"}, tmp_workspace, hooks)
    assert res.success and "lang: python" in res.output

    res = await reg.invoke("memory", {"action": "delete", "key": "lang"}, tmp_workspace, hooks)
    assert res.success

    res = await reg.invoke("memory", {"action": "clear"}, tmp_workspace, hooks)
    assert res.success


async def test_tool_discovery_and_mcp_registration(tmp_workspace: Path, test_config: Config) -> None:
    tools_dir = tmp_workspace / ".ai-agent" / "tools"
    tools_dir.mkdir(parents=True)
    (tools_dir / "custom_ping.py").write_text(
        "from pydantic import BaseModel, Field\n"
        "from tool.base import Tool, ToolInvocation, ToolKind, ToolResult\n\n"
        "class PingParams(BaseModel):\n"
        "    msg: str = Field(...)\n\n"
        "class PingTool(Tool):\n"
        "    name = 'custom_ping'\n"
        "    description = 'Ping tool'\n"
        "    kind = ToolKind.READ\n"
        "    schema = PingParams\n"
        "    async def execute(self, invocation: ToolInvocation) -> ToolResult:\n"
        "        return ToolResult.success_result(f'pong:{invocation.params[\"msg\"]}')\n",
        encoding="utf-8",
    )

    reg = create_default_registry(test_config)
    ToolDiscoveryManager(test_config, reg).discover_from_directories(tmp_workspace)

    res = await reg.invoke("custom_ping", {"msg": "hi"}, tmp_workspace, HookSystem(test_config))
    assert res.success and res.output == "pong:hi"

    # MCP registration & lookup
    mgr = MCPManager(test_config)
    client = MCPClient("srv", MCPServerConfig(command="npx"), tmp_workspace)
    client.status = MCPSeverStatus.CONNECTED
    client._tools["echo"] = MCPToolInfo(
        name="echo",
        description="Echo MCP",
        input_schema={"properties": {"text": {"type": "string"}}, "required": ["text"]},
        server_name="srv",
    )
    mgr._clients["srv"] = client
    assert mgr.register_tools(reg) == 1
    mcp_tool = reg.get("srv__echo")
    assert mcp_tool is not None
    assert mcp_tool.to_openai_schema()["parameters"]["required"] == ["text"]
