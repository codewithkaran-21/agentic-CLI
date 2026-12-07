from pathlib import Path

from pydantic import BaseModel, Field

from tool.base import Tool, ToolInvocation, ToolKind, ToolResult


class GlobParams(BaseModel):
    pattern: str = Field(..., description="Glob pattern to match")
    path: str = Field(".", description="Directory to search in (default: current directory)")


class GlobTool(Tool):
    name = "glob"
    description = "Find files matching a glob pattern. Supports ** for recursive matching."
    kind = ToolKind.READ
    schema = GlobParams

    async def execute(self, invocation: ToolInvocation) -> ToolResult:
        params = GlobParams(**invocation.params)
        try:
            search_path = self.resolve_safe_path(invocation.cwd, params.path)
        except ValueError as e:
            return ToolResult.error_result(str(e))

        if not search_path.exists() or not search_path.is_dir():
            return ToolResult.error_result(f"Directory does not exist: {search_path}")

        try:
            matches = [
                path
                for path in search_path.glob(params.pattern)
                if self._is_safe_match(invocation.cwd, path) and path.is_file()
            ]
        except Exception as e:
            return ToolResult.error_result(f"Error searching: {e}")

        output_lines = []
        for file_path in matches[:1000]:
            try:
                rel_path = file_path.relative_to(invocation.cwd)
            except ValueError:
                rel_path = file_path
            output_lines.append(str(rel_path))

        if len(matches) > 1000:
            output_lines.append("...(limited to 1000 results)")

        return ToolResult.success_result(
            "\n".join(output_lines),
            metadata={"path": str(search_path), "matches": len(matches)},
        )

    def _is_safe_match(self, workspace: Path, path: Path) -> bool:
        try:
            self.resolve_safe_path(workspace, path)
        except ValueError:
            return False
        return True
