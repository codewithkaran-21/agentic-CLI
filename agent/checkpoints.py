from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
from pathlib import Path

from config.loader import get_data_dir

DEFAULT_EXCLUDES = [
    ".git/",
    ".venv/",
    "venv/",
    "node_modules/",
    "__pycache__/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "dist/",
    "build/",
    ".env",
    ".env.*",
]


class ShadowGitManager:
    """Manages an isolated bare Git repository for workspace file snapshots."""

    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd.resolve()
        workspace_hash = hashlib.sha256(str(self.cwd).encode("utf-8")).hexdigest()[:16]
        self.git_dir = get_data_dir() / "shadow_git" / workspace_hash
        self._initialized = False
        self._last_commit: str | None = None

    @property
    def available(self) -> bool:
        return shutil.which("git") is not None

    def _build_env(self, include_repo_env: bool = True) -> dict[str, str]:
        env = os.environ.copy()
        if include_repo_env:
            env["GIT_DIR"] = str(self.git_dir)
            env["GIT_WORK_TREE"] = str(self.cwd)
            env["GIT_INDEX_FILE"] = str(self.git_dir / "index")
        else:
            env.pop("GIT_DIR", None)
            env.pop("GIT_WORK_TREE", None)
            env.pop("GIT_INDEX_FILE", None)
        return env

    async def _run_git(self, *args: str, include_repo_env: bool = True) -> tuple[int, str, str]:
        process = await asyncio.create_subprocess_exec(
            "git",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(self.cwd),
            env=self._build_env(include_repo_env=include_repo_env),
        )
        stdout_data, stderr_data = await process.communicate()
        return (
            process.returncode or 0,
            stdout_data.decode("utf-8", errors="replace").strip(),
            stderr_data.decode("utf-8", errors="replace").strip(),
        )

    def _sync_excludes(self) -> None:
        info_dir = self.git_dir / "info"
        info_dir.mkdir(parents=True, exist_ok=True)
        exclude_file = info_dir / "exclude"

        lines = list(DEFAULT_EXCLUDES)
        gitignore = self.cwd / ".gitignore"
        if gitignore.is_file():
            for line in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and stripped not in lines:
                    lines.append(stripped)

        exclude_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    async def ensure_initialized(self) -> bool:
        if not self.available or not self.cwd.exists():
            return False

        if not self._initialized:
            if not (self.git_dir / "HEAD").exists():
                self.git_dir.mkdir(parents=True, exist_ok=True)
                rc, _, _ = await self._run_git(
                    "init", "--bare", str(self.git_dir), include_repo_env=False
                )
                if rc != 0:
                    return False
                await self._run_git("config", "--file", str(self.git_dir / "config"), "core.bare", "false", include_repo_env=False)
                await self._run_git("config", "--file", str(self.git_dir / "config"), "user.name", "agentic-cli", include_repo_env=False)
                await self._run_git("config", "--file", str(self.git_dir / "config"), "user.email", "agent@local", include_repo_env=False)
                await self._run_git("config", "--file", str(self.git_dir / "config"), "core.autocrlf", "false", include_repo_env=False)
                await self._run_git("config", "--file", str(self.git_dir / "config"), "core.quotepath", "false", include_repo_env=False)
            self._sync_excludes()
            self._initialized = True
        else:
            self._sync_excludes()

        return True

    async def create_snapshot(self, message: str = "checkpoint") -> str | None:
        if not await self.ensure_initialized():
            return None

        rc, _, _ = await self._run_git("add", "-A")
        if rc != 0:
            return None

        rc, tree_sha, _ = await self._run_git("write-tree")
        if rc != 0 or not tree_sha:
            return None

        args = ["commit-tree", tree_sha, "-m", message]
        if self._last_commit:
            rc_check, _, _ = await self._run_git("cat-file", "-e", f"{self._last_commit}^{{commit}}")
            if rc_check == 0:
                args.extend(["-p", self._last_commit])

        rc, commit_sha, _ = await self._run_git(*args)
        if rc != 0 or not commit_sha:
            return None

        self._last_commit = commit_sha
        return commit_sha

    async def restore_snapshot(self, commit_sha: str) -> tuple[bool, str]:
        if not commit_sha:
            return False, "No file snapshot associated with this checkpoint"

        if not await self.ensure_initialized():
            return False, "Git is unavailable or workspace does not exist"

        rc, _, err = await self._run_git("cat-file", "-e", f"{commit_sha}^{{commit}}")
        if rc != 0:
            return False, f"Snapshot {commit_sha[:8]} not found in shadow repository: {err}"

        rc, _, err = await self._run_git("read-tree", "--reset", "-u", commit_sha)
        if rc != 0:
            return False, f"Failed to restore tracked files: {err}"

        rc, _, err = await self._run_git("clean", "-fd")
        if rc != 0:
            return False, f"Failed to clean new files: {err}"

        self._last_commit = commit_sha
        return True, f"Restored workspace files to snapshot {commit_sha[:8]}"
