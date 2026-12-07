import ast
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tokenize

from utils.paths import is_protected_path, resolve_workspace_path
from utils.text import count_tokens


_EXCLUDED_DIRECTORIES = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "build",
    "dist",
    "site-packages",
}
_MAX_SOURCE_BYTES = 1_000_000
_MAX_IMPORTS_PER_FILE = 8
_MAX_SYMBOLS_PER_FILE = 30
_MAX_FILES = 5000
_MAX_TOTAL_SOURCE_BYTES = 50_000_000


@dataclass
class _ModuleSummary:
    path: str
    module_name: str
    imports: list[str]
    imported_modules: list[str]
    symbols: list[str]
    reference_count: int = 0


class RepoMapGenerator:
    def __init__(
        self,
        root: str | Path,
        model_name: str,
        token_budget: int = 1800,
    ) -> None:
        self.root = Path(root).resolve()
        self.model_name = model_name
        self.token_budget = token_budget

    def generate(self) -> str:
        modules = self._extract_modules()
        if not modules:
            return "No Python modules found in the workspace."

        incoming_references: dict[str, int] = {}
        for module in modules:
            for imported in module.imported_modules:
                incoming_references[imported] = incoming_references.get(imported, 0) + 1
                leaf = imported.rsplit(".", 1)[-1]
                incoming_references[leaf] = incoming_references.get(leaf, 0) + 1

        for module in modules:
            module.reference_count = max(
                incoming_references.get(module.module_name, 0),
                incoming_references.get(module.module_name.rsplit(".", 1)[-1], 0),
            )
        modules.sort(key=lambda item: (-item.reference_count, item.path.casefold()))

        lines = [
            "Python repository map (ranked by local import references):"
        ]
        for module in modules:
            heading = (
                f"- {json.dumps(module.path, ensure_ascii=True)} "
                f"(references: {module.reference_count})"
            )
            if not self._fits(lines, heading):
                break
            lines.append(heading)

            if module.imports:
                import_line = f"  imports: {', '.join(module.imports)}"
                if self._fits(lines, import_line):
                    lines.append(import_line)

            for symbol in module.symbols:
                symbol_line = f"  {symbol}"
                if not self._fits(lines, symbol_line):
                    break
                lines.append(symbol_line)

        return "\n".join(lines)

    def _fits(self, lines: list[str], addition: str) -> bool:
        candidate = "\n".join([*lines, addition])
        return count_tokens(candidate, self.model_name) <= self.token_budget

    def _extract_modules(self) -> list[_ModuleSummary]:
        summaries = []
        scanned_files = 0
        total_source_bytes = 0
        for root, directories, filenames in os.walk(self.root, followlinks=False):
            directories[:] = [
                name
                for name in directories
                if name not in _EXCLUDED_DIRECTORIES
                and not is_protected_path(Path(root) / name)
            ]
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                path = Path(root) / filename
                scanned_files += 1
                if scanned_files > _MAX_FILES:
                    return summaries
                try:
                    safe_path = resolve_workspace_path(self.root, path)
                    if is_protected_path(safe_path):
                        continue
                    source_size = safe_path.stat().st_size
                    if source_size > _MAX_SOURCE_BYTES:
                        continue
                    if total_source_bytes + source_size > _MAX_TOTAL_SOURCE_BYTES:
                        return summaries
                    total_source_bytes += source_size
                    with tokenize.open(safe_path) as source_file:
                        source = source_file.read()
                    tree = ast.parse(source, filename=str(safe_path))
                except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
                    continue

                imports, imported_modules = self._extract_imports(tree)
                symbols = self._extract_symbols(tree)
                if not imports and not symbols:
                    continue

                relative_path = safe_path.relative_to(self.root)
                summaries.append(
                    _ModuleSummary(
                        path=relative_path.as_posix(),
                        module_name=self._module_name(relative_path),
                        imports=imports,
                        imported_modules=imported_modules,
                        symbols=symbols,
                    )
                )
        return summaries

    @staticmethod
    def _module_name(path: Path) -> str:
        parts = list(path.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        return ".".join(parts)

    @staticmethod
    def _extract_imports(tree: ast.Module) -> tuple[list[str], list[str]]:
        rendered = []
        module_names = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    rendered.append(
                        f"import {alias.name}"
                        + (f" as {alias.asname}" if alias.asname else "")
                    )
                    module_names.append(alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = "." * node.level + (node.module or "")
                names = ", ".join(alias.name for alias in node.names)
                rendered.append(f"from {module} import {names}")
                if node.module:
                    module_names.append(node.module)
                else:
                    module_names.extend("." * node.level + alias.name for alias in node.names)
        return rendered[:_MAX_IMPORTS_PER_FILE], module_names

    @classmethod
    def _extract_symbols(cls, tree: ast.Module) -> list[str]:
        symbols = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(cls._function_signature(node))
            elif isinstance(node, ast.ClassDef):
                symbols.append(f"class {node.name}")
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        symbols.append(f"  {cls._function_signature(member)}")
                    if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                        break
            if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                break
        return symbols

    @classmethod
    def _function_signature(
        cls, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> str:
        arguments = node.args
        positional = arguments.posonlyargs + arguments.args
        first_default = len(positional) - len(arguments.defaults)
        rendered_args = []
        for index, argument in enumerate(positional):
            rendered = cls._format_argument(argument)
            if index >= first_default:
                rendered += "=..."
            rendered_args.append(rendered)
            if arguments.posonlyargs and index == len(arguments.posonlyargs) - 1:
                rendered_args.append("/")

        if arguments.vararg:
            rendered_args.append(f"*{cls._format_argument(arguments.vararg)}")
        elif arguments.kwonlyargs:
            rendered_args.append("*")

        for argument, default in zip(arguments.kwonlyargs, arguments.kw_defaults):
            rendered = cls._format_argument(argument)
            if default is not None:
                rendered += "=..."
            rendered_args.append(rendered)
        if arguments.kwarg:
            rendered_args.append(f"**{cls._format_argument(arguments.kwarg)}")

        prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
        returns = ""
        if node.returns is not None:
            returns = f" -> {cls._safe_annotation(node.returns)}"
        return f"{prefix}def {node.name}({', '.join(rendered_args)}){returns}"

    @staticmethod
    def _format_argument(argument: ast.arg) -> str:
        if argument.annotation is None:
            return argument.arg
        return f"{argument.arg}: {RepoMapGenerator._safe_annotation(argument.annotation)}"

    @staticmethod
    def _safe_annotation(annotation: ast.expr) -> str:
        if any(
            isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes))
            for node in ast.walk(annotation)
        ):
            return "..."
        rendered = ast.unparse(annotation)
        return rendered if len(rendered) <= 80 else "..."
