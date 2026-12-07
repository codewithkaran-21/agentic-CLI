import asyncio
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from config.config import Config, SandboxConfig, SecurityConfig, ShellEnvironmentPolicy
from rich.console import Console
from saftey.redactor import SecretRedactor
from tool.base import FileDiff, Tool, ToolInvocation, ToolKind, ToolResult
from tool.builtin.grep import GrepTool
from tool.builtin.glob import GlobTool
from tool.builtin.edit_file import EditTool
from tool.builtin.list_dir import ListDirTool
from tool.builtin.read_file import ReadFileTool
from tool.builtin.shell import ShellParams, ShellTool
from tool.builtin.write_file import WriteFileTool
from tool.register import ToolRegistry
from ui.tui import AGENT_THEME, TUI
from utils.paths import WorkspaceEscapeError, is_protected_path, resolve_workspace_path


class WorkspacePathTests(unittest.TestCase):
    def test_rejects_parent_traversal_and_protected_names(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / "workspace"
            workspace.mkdir()
            with self.assertRaises(WorkspaceEscapeError):
                resolve_workspace_path(workspace, "../outside.txt")
            self.assertTrue(is_protected_path(workspace / "nested" / ".env.local"))
            self.assertTrue(is_protected_path(workspace / "keys" / "private.pem"))
            self.assertTrue(
                is_protected_path(
                    workspace / "config" / "secret.json",
                    ["config/*.json"],
                )
            )

    def test_rejects_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / "workspace"
            outside = Path(root) / "outside"
            workspace.mkdir()
            outside.mkdir()
            (outside / "secret.txt").write_text("do not read", encoding="utf-8")
            link = workspace / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as error:
                if os.name == "nt":
                    junction = subprocess.run(
                        ["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if junction.returncode != 0:
                        self.skipTest(f"Symlinks and junctions are unavailable: {error}")
                else:
                    self.skipTest(f"Symlinks are unavailable: {error}")
            with self.assertRaises(WorkspaceEscapeError):
                resolve_workspace_path(workspace, "linked/secret.txt")


class ToolBoundaryTests(unittest.TestCase):
    def test_read_and_grep_block_secret_files(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            (workspace / ".env").write_text("API_KEY=not-for-model", encoding="utf-8")
            (workspace / "app.txt").write_text("ordinary text", encoding="utf-8")
            config = Config(cwd=workspace)
            invocation = ToolInvocation({"path": ".env"}, workspace)

            read_result = asyncio.run(ReadFileTool(config).execute(invocation))
            grep_result = asyncio.run(
                GrepTool(config).execute(
                    ToolInvocation({"pattern": ".*", "path": "."}, workspace)
                )
            )

            self.assertFalse(read_result.success)
            self.assertNotIn("not-for-model", read_result.to_model_output())
            self.assertNotIn("not-for-model", grep_result.output)
            self.assertIn("ordinary text", grep_result.output)

    def test_glob_does_not_return_protected_files(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            (workspace / ".env").write_text("sensitive", encoding="utf-8")
            (workspace / "visible.txt").write_text("visible", encoding="utf-8")
            result = asyncio.run(
                GlobTool(Config(cwd=workspace)).execute(
                    ToolInvocation({"pattern": "*", "path": "."}, workspace)
                )
            )
            self.assertIn("visible.txt", result.output)
            self.assertNotIn(".env", result.output)

    def test_directory_listing_hides_protected_files_even_when_hidden_requested(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            (workspace / ".env").write_text("sensitive", encoding="utf-8")
            (workspace / "visible.txt").write_text("visible", encoding="utf-8")
            result = asyncio.run(
                ListDirTool(Config(cwd=workspace)).execute(
                    ToolInvocation(
                        {"path": ".", "include_hidden": True},
                        workspace,
                    )
                )
            )
            self.assertIn("visible.txt", result.output)
            self.assertNotIn(".env", result.output)

    def test_write_and_edit_refuse_protected_files(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            secret_file = workspace / ".env"
            secret_file.write_text("unchanged", encoding="utf-8")
            config = Config(cwd=workspace)
            write_result = asyncio.run(
                WriteFileTool(config).execute(
                    ToolInvocation(
                        {"path": ".env", "content": "overwrite"},
                        workspace,
                    )
                )
            )
            edit_result = asyncio.run(
                EditTool(config).execute(
                    ToolInvocation(
                        {
                            "path": ".env",
                            "old_string": "unchanged",
                            "new_string": "changed",
                        },
                        workspace,
                    )
                )
            )
            self.assertFalse(write_result.success)
            self.assertFalse(edit_result.success)
            self.assertEqual(secret_file.read_text(encoding="utf-8"), "unchanged")

    def test_shell_rejects_outside_working_directory(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root) / "workspace"
            outside = Path(root) / "outside"
            workspace.mkdir()
            outside.mkdir()
            result = asyncio.run(
                ShellTool(Config(cwd=workspace)).execute(
                    ToolInvocation(
                        {"command": "echo should-not-run", "cwd": str(outside)},
                        workspace,
                    )
                )
            )
            self.assertFalse(result.success)
            self.assertIn("outside the workspace", result.error)


class RedactionTests(unittest.TestCase):
    def test_scrubs_environment_literals_and_common_credentials(self) -> None:
        redactor = SecretRedactor(
            environment={"SERVICE_TOKEN": "env-secret-value-123"},
            minimum_length=8,
        )
        text = "env-secret-value-123 sk-or-v1-" + "a" * 24
        text += " github_pat_" + "b" * 24
        text += " ghp_" + "c" * 24
        text += " AKIA" + "D" * 16
        text += " Bearer bearer-secret-value"
        text += " abcdefgh.ijklmnop.qrstuvwx"
        text += " postgres://dbuser:db-password@localhost/app"
        text += "\n-----BEGIN PRIVATE KEY-----\nprivate bytes\n-----END PRIVATE KEY-----"

        scrubbed, count = redactor.scrub_text(text)

        self.assertGreaterEqual(count, 8)
        for secret in (
            "env-secret-value-123",
            "sk-or-v1-",
            "github_pat_",
            "ghp_",
            "AKIA",
            "bearer-secret-value",
            "db-password",
            "private bytes",
        ):
            self.assertNotIn(secret, scrubbed)

    def test_scrubs_error_metadata_and_diffs(self) -> None:
        redactor = SecretRedactor(environment={"API_KEY": "configured-secret-123"})
        result = ToolResult(
            success=False,
            output="configured-secret-123",
            error="failed with configured-secret-123",
            metadata={"detail": ["configured-secret-123"]},
            diff=FileDiff(
                path=Path("configured-secret-123.txt"),
                old_content="configured-secret-123",
                new_content="updated",
            ),
        )
        result = redactor.scrub_result(result)
        self.assertNotIn("configured-secret-123", result.to_model_output())
        self.assertNotIn("configured-secret-123", result.metadata["detail"][0])
        self.assertNotIn("configured-secret-123", result.diff.old_content)
        self.assertNotIn("configured-secret-123", str(result.diff.path))
        self.assertGreater(result.metadata["redaction_count"], 0)

    def test_scrubs_saved_assistant_and_tool_messages_not_user_messages(self) -> None:
        redactor = SecretRedactor(environment={"API_KEY": "configured-secret-123"})
        history = [
            {"role": "user", "content": "Please check configured-secret-123"},
            {
                "role": "assistant",
                "content": "The value was configured-secret-123",
                "tool_calls": [
                    {
                        "function": {
                            "name": "shell",
                            "arguments": '{"command":"echo configured-secret-123"}',
                        }
                    }
                ],
            },
            {"role": "tool", "content": "configured-secret-123"},
        ]

        scrubbed, count = redactor.scrub_message_history(history)

        self.assertGreater(count, 0)
        self.assertIn("configured-secret-123", scrubbed[0]["content"])
        self.assertNotIn("configured-secret-123", scrubbed[1]["content"])
        self.assertNotIn(
            "configured-secret-123",
            scrubbed[1]["tool_calls"][0]["function"]["arguments"],
        )
        self.assertNotIn("configured-secret-123", scrubbed[2]["content"])
        self.assertIn("configured-secret-123", history[1]["content"])

    def test_registry_scrubs_before_after_tool_hook(self) -> None:
        class SecretTool(Tool):
            name = "secret_tool"
            kind = ToolKind.READ
            schema = {"type": "object", "properties": {}}

            async def execute(self, invocation: ToolInvocation) -> ToolResult:
                return ToolResult.success_result("configured-secret-123")

        class Hooks:
            received = None

            async def trigger_before_tool(self, name, params):
                return None

            async def trigger_after_tool(self, name, params, result):
                self.received = result.output

        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            config = Config(
                cwd=workspace,
                shell_environment=ShellEnvironmentPolicy(
                    set_vars={"SERVICE_TOKEN": "configured-secret-123"}
                ),
            )
            registry = ToolRegistry(config)
            registry.register(SecretTool(config))
            hooks = Hooks()
            result = asyncio.run(
                registry.invoke("secret_tool", {}, workspace, hooks)
            )
            self.assertNotIn("configured-secret-123", result.output)
            self.assertNotIn("configured-secret-123", hooks.received)


class DockerCommandTests(unittest.TestCase):
    def test_docker_command_has_limits_and_masks_protected_files(self) -> None:
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as masks:
            workspace = Path(root)
            (workspace / ".env").write_text("never mount this content", encoding="utf-8")
            config = Config(cwd=workspace, sandbox=SandboxConfig(mode="docker"))
            tool = ShellTool(config)

            command = tool._docker_command(
                "cat .env",
                workspace,
                "/workspace",
                "agentic-sandbox-test",
                Path(masks),
                config.sandbox,
            )
            arguments = " ".join(command)

            for expected in (
                "--network none",
                "--memory 512m",
                "--memory-swap 512m",
                "--cpus 1.0",
                "--pids-limit 64",
                "--cap-drop ALL",
                "no-new-privileges",
                "target=/workspace/.env,readonly",
            ):
                self.assertIn(expected, arguments)
            self.assertNotIn("never mount this content", arguments)
            self.assertIn("/bin/sh -c cat .env", arguments)

    def test_explicit_outside_workspace_override_mounts_only_selected_directory(self) -> None:
        async def run_test():
            with tempfile.TemporaryDirectory() as root:
                root_path = Path(root)
                workspace = root_path / "workspace"
                outside = root_path / "outside"
                workspace.mkdir()
                outside.mkdir()
                config = Config(
                    cwd=workspace,
                    sandbox=SandboxConfig(mode="docker"),
                    security=SecurityConfig(allow_outside_workspace=True),
                )
                tool = ShellTool(config)
                tool._docker_availability_error = AsyncMock(return_value=None)
                process = type(
                    "Process",
                    (),
                    {
                        "returncode": 0,
                        "communicate": AsyncMock(return_value=(b"ok", b"")),
                    },
                )()
                with patch(
                    "tool.builtin.shell.asyncio.create_subprocess_exec",
                    new=AsyncMock(return_value=process),
                ) as create_process:
                    result = await tool._execute_docker(
                        ShellParams(command="echo ok"),
                        outside,
                        {},
                    )
                command = create_process.await_args.args
                self.assertTrue(
                    any(f"source={outside},target=/workspace" in item for item in command)
                )
                self.assertTrue(result.success)

        asyncio.run(run_test())

    def test_docker_timeout_removes_container(self) -> None:
        class FakeProcess:
            def __init__(self, timeout=False):
                self.returncode = None if timeout else 0
                self.timeout = timeout
                self.killed = False

            async def communicate(self):
                if self.timeout:
                    raise asyncio.TimeoutError()
                return b"", b""

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                return self.returncode

        async def run_test():
            with tempfile.TemporaryDirectory() as root:
                workspace = Path(root)
                config = Config(
                    cwd=workspace,
                    sandbox=SandboxConfig(mode="docker"),
                )
                tool = ShellTool(config)
                tool._docker_availability_error = AsyncMock(return_value=None)
                run_process = FakeProcess(timeout=True)
                cleanup_process = FakeProcess()
                with patch(
                    "tool.builtin.shell.asyncio.create_subprocess_exec",
                    new=AsyncMock(side_effect=[run_process, cleanup_process]),
                ) as create_process:
                    result = await tool.execute(
                        ToolInvocation(
                            {"command": "sleep 10", "timeout": 1},
                            workspace,
                        )
                    )

                self.assertFalse(result.success)
                self.assertTrue(result.metadata["timed_out"])
                self.assertTrue(run_process.killed)
                self.assertEqual(create_process.await_count, 2)
                cleanup_call = create_process.await_args_list[1]
                self.assertEqual(
                    cleanup_call.args[:3],
                    ("docker", "rm", "-f"),
                )

        asyncio.run(run_test())

    def test_docker_unavailable_does_not_fall_back_by_default(self) -> None:
        async def run_test():
            with tempfile.TemporaryDirectory() as root:
                workspace = Path(root)
                tool = ShellTool(
                    Config(cwd=workspace, sandbox=SandboxConfig(mode="docker"))
                )
                tool._docker_availability_error = AsyncMock(
                    return_value="Docker daemon is unavailable"
                )
                tool._execute_host = AsyncMock()
                result = await tool.execute(
                    ToolInvocation({"command": "echo host"}, workspace)
                )
                self.assertFalse(result.success)
                tool._execute_host.assert_not_awaited()

        asyncio.run(run_test())


class ConversationHistoryTests(unittest.TestCase):
    def test_tui_renders_restored_user_assistant_and_tool_messages(self) -> None:
        console = Console(
            record=True,
            theme=AGENT_THEME,
            width=100,
            file=io.StringIO(),
        )
        tui = TUI(Config(), console)
        tui.print_conversation_history(
            [
                {"role": "system", "content": "system prompt"},
                {"role": "user", "content": "old user question"},
                {
                    "role": "assistant",
                    "content": "old assistant answer",
                    "tool_calls": [{"function": {"name": "read_file"}}],
                },
                {"role": "tool", "tool_call_id": "call-123456", "content": "old tool result"},
            ],
            redaction_count=1,
        )

        rendered = console.export_text()
        for expected in (
            "Resumed conversation history",
            "old user question",
            "old assistant answer",
            "read_file",
            "old tool result",
            "Redacted 1 historical secret value(s)",
        ):
            self.assertIn(expected, rendered)
        self.assertNotIn("system prompt", rendered)


if __name__ == "__main__":
    unittest.main()
