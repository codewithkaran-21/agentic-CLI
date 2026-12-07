from pathlib import Path
import shutil
import subprocess
from typing import Callable

from tool.base import ToolResult

try:
    import tree_sitter as _ts
    import tree_sitter_go as _ts_go
    import tree_sitter_javascript as _ts_js
    import tree_sitter_rust as _ts_rust
    import tree_sitter_typescript as _ts_ts

    _TREE_SITTER_AVAILABLE = True
except ImportError:
    _TREE_SITTER_AVAILABLE = False

_MAX_DIAGNOSTICS = 5
_JS_EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs"}
_NODE_CHECK_EXTENSIONS = {".js", ".mjs", ".cjs"}
_TS_EXTENSIONS = {".ts", ".mts", ".cts"}
_TSX_EXTENSIONS = {".tsx"}
_GO_EXTENSIONS = {".go"}
_RUST_EXTENSIONS = {".rs"}


def _build_parsers() -> dict[str, "_ts.Parser"]:
    if not _TREE_SITTER_AVAILABLE:
        return {}
    specs: dict[str, Callable[[], object]] = {
        "js": _ts_js.language,
        "ts": _ts_ts.language_typescript,
        "tsx": _ts_ts.language_tsx,
        "go": _ts_go.language,
        "rust": _ts_rust.language,
    }
    return {key: _ts.Parser(_ts.Language(fn())) for key, fn in specs.items()}


_PARSERS = _build_parsers()


def _language_for_suffix(suffix: str) -> str:
    if suffix in _JS_EXTENSIONS:
        return "js"
    if suffix in _TS_EXTENSIONS:
        return "ts"
    if suffix in _TSX_EXTENSIONS:
        return "tsx"
    if suffix in _GO_EXTENSIONS:
        return "go"
    if suffix in _RUST_EXTENSIONS:
        return "rust"
    return ""


def _check_python(path: Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8")
        compile(source, str(path), "exec")
    except SyntaxError as error:
        line = error.lineno or 1
        return [f"{path.name}:{line}: {error.msg}"]
    except (OSError, UnicodeError, ValueError) as error:
        return [f"{path.name}: unable to check syntax: {error}"]
    return []


def _collect_treesitter_errors(node: "_ts.Node", filename: str, out: list[str], seen_lines: set[int]) -> None:
    if len(out) >= _MAX_DIAGNOSTICS:
        return
    if node.type == "ERROR" or node.is_missing:
        line = node.start_point[0] + 1
        if line not in seen_lines:
            seen_lines.add(line)
            if node.is_missing:
                out.append(f"{filename}:{line}: Missing expected '{node.type}'")
            else:
                snippet = (node.text or b"").decode("utf-8", errors="replace").splitlines()[0][:40] if node.text else ""
                detail = f" near '{snippet}'" if snippet.strip() else ""
                out.append(f"{filename}:{line}: Syntax error{detail}")
        return
    for child in node.children:
        if child.has_error or child.is_missing:
            _collect_treesitter_errors(child, filename, out, seen_lines)
            if len(out) >= _MAX_DIAGNOSTICS:
                break


def _check_treesitter(path: Path, lang_key: str) -> list[str]:
    parser = _PARSERS.get(lang_key)
    if parser is None:
        return []
    try:
        raw = path.read_bytes()
    except OSError as error:
        return [f"{path.name}: unable to read file: {error}"]

    tree = parser.parse(raw)
    if not tree.root_node.has_error:
        return []

    diagnostics: list[str] = []
    _collect_treesitter_errors(tree.root_node, path.name, diagnostics, set())
    return diagnostics


def _check_node_syntax(path: Path) -> list[str]:
    node_bin = shutil.which("node")
    if not node_bin:
        return []
    try:
        proc = subprocess.run(
            [node_bin, "--check", str(path)],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode == 0:
        return []
    lines = [line.strip() for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
    summary = lines[0] if lines else "SyntaxError"
    return [f"{path.name}: {summary}"]


def _check_gofmt_syntax(path: Path) -> list[str]:
    gofmt_bin = shutil.which("gofmt")
    if not gofmt_bin:
        return []
    try:
        proc = subprocess.run(
            [gofmt_bin, "-e", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode == 0:
        return []
    errors = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
    return [f"{path.name}: {err}" for err in errors[:_MAX_DIAGNOSTICS]]


def run_post_edit_diagnostics(path: str | Path) -> list[str]:
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix in {".py", ".pyi"}:
        return _check_python(path)

    lang_key = _language_for_suffix(suffix)
    if not lang_key:
        return []

    diagnostics = _check_treesitter(path, lang_key)
    if not diagnostics:
        if suffix in _NODE_CHECK_EXTENSIONS:
            diagnostics = _check_node_syntax(path)
        elif suffix in _GO_EXTENSIONS:
            diagnostics = _check_gofmt_syntax(path)
    return diagnostics


def append_post_edit_diagnostics(result: ToolResult, path: str | Path) -> ToolResult:
    diagnostics = run_post_edit_diagnostics(path)
    if diagnostics:
        result.output += "\n\n[Diagnostics]\n" + "\n".join(diagnostics)
        result.metadata["diagnostics"] = diagnostics
    return result
