from pathlib import Path

from tool.base import ToolResult


def run_post_edit_diagnostics(path: str | Path) -> list[str]:
    path = Path(path)
    if path.suffix.lower() not in {".py", ".pyi"}:
        return []

    try:
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
    except SyntaxError as error:
        line = error.lineno or 1
        return [f"{path.name}:{line}: {error.msg}"]
    except (OSError, UnicodeError, ValueError) as error:
        return [f"{path.name}: unable to check syntax: {error}"]
    return []


def append_post_edit_diagnostics(result: ToolResult, path: str | Path) -> ToolResult:
    diagnostics = run_post_edit_diagnostics(path)
    if diagnostics:
        result.output += "\n\n[Diagnostics]\n" + "\n".join(diagnostics)
        result.metadata["diagnostics"] = diagnostics
    return result
