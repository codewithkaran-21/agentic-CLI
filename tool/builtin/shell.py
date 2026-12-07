import asyncio
import fnmatch
import logging
import os
import signal
import sys
import tempfile
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

from config.config import SandboxConfig
from tool.base import Tool, ToolConfirmation, ToolInvocation, ToolKind, ToolResult


logger = logging.getLogger(__name__)

BLOCKED_COMMANDS = {
    "rm -rf /",
    "rm -rf ~",
    "rm -rf /*",
    "dd if=/dev/zero",
    "dd if=/dev/random",
    "mkfs",
    "fdisk",
    "parted",
    ":(){ :|:& };:",
    "chmod 777 /",
    "chmod -R 777",
    "shutdown",
    "reboot",
    "halt",
    "poweroff",
    "init 0",
    "init 6",
}


class ShellParams(BaseModel):
    command: str = Field(..., description="The shell command to execute")
    timeout: int = Field(120, ge=1, le=600, description="Timeout in seconds (default: 120)")
    cwd: str | None = Field(None, description="Working directory for the command")


class ShellTool(Tool):
    name = "shell"
    kind = ToolKind.SHELL
    description = "Execute a shell command. Use this for running system commands, scripts and CLI tools."
    schema = ShellParams

    async def get_confirmation(self, invocation: ToolInvocation) -> ToolConfirmation | None:
        params = ShellParams(**invocation.params)
        cwd = self._resolve_cwd(invocation, params)
        command = params.command
        is_blocked = any(blocked in command.lower() for blocked in BLOCKED_COMMANDS)
        return ToolConfirmation(
            tool_name=self.name,
            params=invocation.params,
            description=f"Execute{' (BLOCKED)' if is_blocked else ''}: {command}",
            command=command,
            affected_paths=[cwd],
            is_dangerous=is_blocked,
        )

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = ShellParams(**invocation.params)
        command = params.command.lower().strip()
        sandbox_mode = self._sandbox_mode()

        if any(blocked in command for blocked in BLOCKED_COMMANDS):
            return ToolResult.error_result(
                f"Command blocked for safety: {params.command}",
                metadata={"blocked": True, "sandbox_mode": sandbox_mode},
            )

        try:
            cwd = self._resolve_cwd(invocation, params)
        except ValueError as e:
            return ToolResult.error_result(
                str(e), metadata={"sandbox_mode": sandbox_mode}
            )

        env = self._build_environment()
        if sandbox_mode == "docker":
            result = await self._execute_docker(params, cwd, env)
        else:
            result = await self._execute_host(params.command, cwd, env, params.timeout)
        result.metadata.setdefault("sandbox_mode", sandbox_mode)
        return result

    def _resolve_cwd(self, invocation: ToolInvocation, params: ShellParams) -> Path:
        cwd = self.resolve_safe_path(invocation.cwd, params.cwd)
        if not cwd.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd}")
        return cwd

    def _sandbox_mode(self) -> str:
        sandbox = getattr(self.config, "sandbox", None)
        return getattr(sandbox, "mode", "host")

    async def _execute_host(
        self, command: str, cwd: Path, env: dict[str, str], timeout: int
    ) -> ToolResult:
        if sys.platform == "win32":
            shell_cmd = ["cmd.exe", "/c", command]
        else:
            shell_cmd = ["/bin/bash", "-c", command]

        try:
            process = await asyncio.create_subprocess_exec(
                *shell_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
                start_new_session=True,
            )
        except OSError as e:
            return ToolResult.error_result(f"Failed to start shell command: {e}")

        try:
            stdout_data, stderr_data = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            self._kill_host_process(process)
            await process.wait()
            return ToolResult.error_result(f"Command timed out after {timeout}s")

        return self._process_result(
            stdout_data,
            stderr_data,
            process.returncode or 0,
            {"sandbox_mode": "host"},
        )

    async def _execute_docker(
        self, params: ShellParams, cwd: Path, env: dict[str, str]
    ) -> ToolResult:
        sandbox = self.config.sandbox
        availability_error = await self._docker_availability_error(env)
        if availability_error:
            if sandbox.fallback_to_host:
                result = await self._execute_host(
                    params.command, cwd, env, params.timeout
                )
                result.metadata["sandbox_fallback"] = True
                return result
            return ToolResult.error_result(
                availability_error,
                metadata={"sandbox_mode": "docker"},
            )

        configured_workspace = Path(self.config.cwd).resolve()
        workspace = configured_workspace
        if not cwd.is_relative_to(configured_workspace):
            workspace = cwd
        try:
            relative_cwd = cwd.relative_to(workspace).as_posix()
        except ValueError:
            return ToolResult.error_result(
                "Docker sandbox working directory must be inside the workspace.",
                metadata={"sandbox_mode": "docker"},
            )
        container_cwd = "/workspace"
        if relative_cwd != ".":
            container_cwd = f"/workspace/{relative_cwd}"
        container_name = f"agentic-sandbox-{uuid.uuid4().hex}"

        try:
            with tempfile.TemporaryDirectory(prefix="agentic-sandbox-mask-") as temp_dir:
                command = self._docker_command(
                    params.command,
                    workspace,
                    container_cwd,
                    container_name,
                    Path(temp_dir),
                    sandbox,
                )
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=workspace,
                    env=env,
                )
                try:
                    stdout_data, stderr_data = await asyncio.wait_for(
                        process.communicate(), timeout=params.timeout
                    )
                except asyncio.TimeoutError:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
                    cleanup_error = await self._remove_container(container_name, env)
                    message = f"Command timed out after {params.timeout}s"
                    if cleanup_error:
                        message += f"; container cleanup failed: {cleanup_error}"
                    return ToolResult.error_result(
                        message,
                        metadata={"sandbox_mode": "docker", "timed_out": True},
                    )
                except asyncio.CancelledError:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
                    cleanup_error = await self._remove_container(container_name, env)
                    if cleanup_error:
                        logger.warning(
                            "Failed to clean up sandbox container %s: %s",
                            container_name,
                            cleanup_error,
                        )
                    raise

        except OSError as e:
            return ToolResult.error_result(
                f"Failed to start Docker sandbox: {e}",
                metadata={"sandbox_mode": "docker"},
            )

        result = self._process_result(
            stdout_data,
            stderr_data,
            process.returncode or 0,
            {"sandbox_mode": "docker"},
        )
        return result

    async def _docker_availability_error(self, env: dict[str, str]) -> str | None:
        try:
            process = await asyncio.create_subprocess_exec(
                "docker",
                "info",
                "--format",
                "{{.ServerVersion}}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except FileNotFoundError:
            return "Docker CLI is unavailable."
        except OSError as e:
            return f"Failed to check Docker availability: {e}"

        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
        except asyncio.TimeoutError:
            if process.returncode is None:
                process.kill()
            await process.wait()
            return "Timed out while checking Docker daemon availability."
        if process.returncode != 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            return f"Docker daemon is unavailable: {message or 'docker info failed'}"
        return None

    def _docker_command(
        self,
        shell_command: str,
        workspace: Path,
        container_cwd: str,
        container_name: str,
        mask_directory: Path,
        sandbox: SandboxConfig,
    ) -> list[str]:
        network = "bridge" if sandbox.network_enabled else "none"
        command = [
            "docker",
            "run",
            "--rm",
            "--init",
            "--pull=never",
            "--name",
            container_name,
            "--network",
            network,
            "--memory",
            sandbox.memory_limit,
            "--memory-swap",
            sandbox.memory_limit,
            "--cpus",
            str(sandbox.cpus),
            "--pids-limit",
            str(sandbox.pids_limit),
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--mount",
            f"type=bind,source={workspace},target=/workspace",
            "--workdir",
            container_cwd,
        ]

        for name in self.config.shell_environment.set_vars:
            command.extend(["--env", name])

        protected_paths = self._find_protected_paths(workspace)
        for index, path in enumerate(protected_paths):
            relative = path.relative_to(workspace).as_posix()
            mask_path = mask_directory / f"mask-{index}"
            if path.is_dir():
                mask_path.mkdir()
            else:
                mask_path.touch()
            target = f"/workspace/{relative}"
            command.extend(
                [
                    "--mount",
                    f"type=bind,source={mask_path},target={target},readonly",
                ]
            )

        command.extend(
            [
                self.config.sandbox.image,
                "/bin/sh",
                "-c",
                shell_command,
            ]
        )
        return command

    def _find_protected_paths(self, workspace: Path) -> list[Path]:
        protected: list[Path] = []
        for root, dirs, filenames in os.walk(workspace, topdown=True, followlinks=False):
            current = Path(root)
            retained_dirs = []
            for name in dirs:
                path = current / name
                if self.is_path_protected(path):
                    protected.append(path)
                else:
                    retained_dirs.append(name)
            dirs[:] = retained_dirs

            for name in filenames:
                path = current / name
                if self.is_path_protected(path):
                    protected.append(path)
        return protected

    async def _remove_container(self, name: str, env: dict[str, str]) -> str | None:
        try:
            process = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=10)
            except asyncio.TimeoutError:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                return "docker rm -f timed out"
        except OSError as e:
            return str(e)
        if process.returncode != 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            if "no such container" in message.lower():
                return None
            return message or "docker rm failed"
        return None

    @staticmethod
    def _kill_host_process(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        if sys.platform != "win32":
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            process.kill()

    @staticmethod
    def _process_result(
        stdout_data: bytes,
        stderr_data: bytes,
        exit_code: int,
        metadata: dict[str, object],
    ) -> ToolResult:
        stdout = stdout_data.decode("utf-8", errors="replace")
        stderr = stderr_data.decode("utf-8", errors="replace")
        output = stdout.rstrip() if stdout.strip() else ""
        if stderr.strip():
            output += ("\n--- stderr ---\n" if output else "") + stderr.rstrip()
        if exit_code != 0:
            output += f"\nExit code: {exit_code}"
        if len(output) > 100 * 1024:
            output = output[: 100 * 1024] + "\n... [output truncated]"
        return ToolResult(
            success=exit_code == 0,
            output=output,
            error=stderr if exit_code != 0 else None,
            metadata={"exit_code": exit_code, **metadata},
        )

    def _build_environment(self) -> dict[str, str]:
        env = os.environ.copy()
        shell_environment = getattr(self.config, "shell_environment", None)

        if shell_environment and not shell_environment.ignore_default_excludes:
            for pattern in shell_environment.exclude_patterns:
                keys_to_remove = [
                    key
                    for key in env
                    if fnmatch.fnmatch(key.upper(), pattern.upper())
                ]
                for key in keys_to_remove:
                    del env[key]

        if shell_environment and shell_environment.set_vars:
            env.update(shell_environment.set_vars)
        return env
