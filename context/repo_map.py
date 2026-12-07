import ast
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tokenize
from typing import Callable

from utils.paths import is_protected_path, resolve_workspace_path
from utils.text import count_tokens

try:
    import tree_sitter as _ts
    import tree_sitter_go as _ts_go
    import tree_sitter_javascript as _ts_js
    import tree_sitter_rust as _ts_rust
    import tree_sitter_typescript as _ts_ts

    _TREE_SITTER_AVAILABLE = True
except ImportError:
    _TREE_SITTER_AVAILABLE = False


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
    "target",
    "site-packages",
}
_MAX_SOURCE_BYTES = 1_000_000
_MAX_IMPORTS_PER_FILE = 8
_MAX_SYMBOLS_PER_FILE = 30
_MAX_FILES = 5000
_MAX_TOTAL_SOURCE_BYTES = 50_000_000
_JS_EXTENSIONS = {".js", ".jsx", ".mjs", ".cjs"}
_TS_EXTENSIONS = {".ts", ".mts", ".cts"}
_TSX_EXTENSIONS = {".tsx"}
_GO_EXTENSIONS = {".go"}
_RUST_EXTENSIONS = {".rs"}
_SUPPORTED_EXTENSIONS = (
    {".py"} | _JS_EXTENSIONS | _TS_EXTENSIONS | _TSX_EXTENSIONS | _GO_EXTENSIONS | _RUST_EXTENSIONS
)


@dataclass
class _ModuleSummary:
    path: str
    module_keys: list[str]
    imports: list[str]
    imported_refs: list[str]
    symbols: list[str]
    reference_count: int = 0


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


class RepoMapGenerator:
    """Generates a token-budgeted repository map across Python, JS/TS, Go, and Rust."""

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
            return "No supported source modules found in the workspace."

        incoming_references: dict[str, int] = {}
        for module in modules:
            for ref in module.imported_refs:
                incoming_references[ref] = incoming_references.get(ref, 0) + 1
                leaf = ref.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[-1]
                if leaf:
                    incoming_references[leaf] = incoming_references.get(leaf, 0) + 1

        for module in modules:
            module.reference_count = max(
                (incoming_references.get(key, 0) for key in module.module_keys),
                default=0,
            )

        modules.sort(key=lambda item: (-item.reference_count, item.path.casefold()))

        lines = [
            "Repository map (ranked by local import references):"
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
        summaries: list[_ModuleSummary] = []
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
                suffix = Path(filename).suffix.lower()
                if suffix not in _SUPPORTED_EXTENSIONS:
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

                    relative_path = safe_path.relative_to(self.root)
                    if suffix == ".py":
                        summary = self._extract_python_module(safe_path, relative_path)
                    else:
                        summary = self._extract_treesitter_module(safe_path, relative_path, suffix)
                except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
                    continue

                if summary is not None:
                    summaries.append(summary)

        return summaries

    def _extract_python_module(
        self, safe_path: Path, relative_path: Path
    ) -> _ModuleSummary | None:
        with tokenize.open(safe_path) as source_file:
            source = source_file.read()
        tree = ast.parse(source, filename=str(safe_path))

        imports, imported_modules = self._extract_imports(tree)
        symbols = self._extract_symbols(tree)
        if not imports and not symbols:
            return None

        mod_name = self._module_name(relative_path)
        keys = [mod_name, mod_name.rsplit(".", 1)[-1]]
        return _ModuleSummary(
            path=relative_path.as_posix(),
            module_keys=[k for k in keys if k],
            imports=imports,
            imported_refs=imported_modules,
            symbols=symbols,
        )

    def _extract_treesitter_module(
        self, safe_path: Path, relative_path: Path, suffix: str
    ) -> _ModuleSummary | None:
        lang_key = self._language_for_suffix(suffix)
        parser = _PARSERS.get(lang_key)
        if parser is None:
            return None

        raw = safe_path.read_bytes()
        tree = parser.parse(raw)
        root = tree.root_node

        if lang_key in {"js", "ts", "tsx"}:
            imports, refs, symbols = self._extract_js_ts(root, relative_path)
        elif lang_key == "go":
            imports, refs, symbols = self._extract_go(root)
        elif lang_key == "rust":
            imports, refs, symbols = self._extract_rust(root)
        else:
            return None

        if not imports and not symbols:
            return None

        return _ModuleSummary(
            path=relative_path.as_posix(),
            module_keys=self._non_python_keys(relative_path, lang_key),
            imports=imports[:_MAX_IMPORTS_PER_FILE],
            imported_refs=refs,
            symbols=symbols[:_MAX_SYMBOLS_PER_FILE],
        )

    @staticmethod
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

    @staticmethod
    def _non_python_keys(relative_path: Path, lang_key: str) -> list[str]:
        posix_no_ext = relative_path.with_suffix("").as_posix()
        stem = relative_path.stem
        keys = [posix_no_ext, relative_path.as_posix()]
        if stem in {"index", "mod", "lib", "main"} and relative_path.parent != Path("."):
            keys.append(relative_path.parent.as_posix())
            keys.append(relative_path.parent.name)
        else:
            keys.append(stem)
        if lang_key == "go" and relative_path.parent != Path("."):
            keys.append(relative_path.parent.as_posix())
            keys.append(relative_path.parent.name)
        return [k for k in dict.fromkeys(keys) if k]

    @staticmethod
    def _node_text(node: "_ts.Node | None") -> str:
        if node is None or node.text is None:
            return ""
        return node.text.decode("utf-8", errors="replace").strip()

    @staticmethod
    def _strip_quotes(text: str) -> str:
        if len(text) >= 2 and text[0] in {'"', "'", "`"} and text[-1] == text[0]:
            return text[1:-1]
        return text

    @staticmethod
    def _first_child(node: "_ts.Node", *types: str) -> "_ts.Node | None":
        for child in node.children:
            if child.type in types:
                return child
        return None

    @staticmethod
    def _compact_params(text: str, max_len: int = 80) -> str:
        collapsed = " ".join(text.split())
        if len(collapsed) <= max_len:
            return collapsed
        return "(...)"

    # ── JS / TS extraction ──────────────────────────────────────────────

    def _extract_js_ts(
        self, root: "_ts.Node", relative_path: Path
    ) -> tuple[list[str], list[str], list[str]]:
        imports: list[str] = []
        refs: list[str] = []
        symbols: list[str] = []

        for child in root.children:
            node = child
            if node.type == "export_statement":
                inner = self._first_child(
                    node,
                    "class_declaration",
                    "abstract_class_declaration",
                    "function_declaration",
                    "generator_function_declaration",
                    "interface_declaration",
                    "type_alias_declaration",
                    "enum_declaration",
                    "lexical_declaration",
                    "variable_declaration",
                )
                if inner is None:
                    continue
                node = inner

            if node.type == "import_statement":
                source_node = self._first_child(node, "string")
                if source_node is not None:
                    spec = self._strip_quotes(self._node_text(source_node))
                    imports.append(f"import '{spec}'")
                    if spec.startswith("."):
                        resolved = (relative_path.parent / spec).as_posix()
                        normalized = os.path.normpath(resolved).replace("\\", "/")
                        refs.append(Path(normalized).with_suffix("").as_posix())
                    else:
                        refs.append(spec)
            elif node.type in {"class_declaration", "abstract_class_declaration"}:
                name_node = self._first_child(node, "type_identifier", "identifier")
                if name_node:
                    symbols.append(f"class {self._node_text(name_node)}")
                    body = self._first_child(node, "class_body")
                    if body:
                        for member in body.children:
                            if member.type in {"method_definition", "method_signature"}:
                                m_name = self._first_child(member, "property_identifier")
                                m_params = self._first_child(member, "formal_parameters")
                                m_ret = self._first_child(member, "type_annotation")
                                if m_name:
                                    sig = f"  {self._node_text(m_name)}{self._compact_params(self._node_text(m_params) or '()')}"
                                    if m_ret:
                                        sig += self._node_text(m_ret)
                                    symbols.append(sig)
                            if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                                break
            elif node.type in {"function_declaration", "generator_function_declaration"}:
                fn_name = self._first_child(node, "identifier")
                params = self._first_child(node, "formal_parameters")
                ret = self._first_child(node, "type_annotation")
                if fn_name:
                    prefix = "async " if "async " in self._node_text(node).split("(", 1)[0] else ""
                    sig = f"{prefix}function {self._node_text(fn_name)}{self._compact_params(self._node_text(params) or '()')}"
                    if ret:
                        sig += self._node_text(ret)
                    symbols.append(sig)
            elif node.type == "interface_declaration":
                iface_name = self._first_child(node, "type_identifier")
                if iface_name:
                    symbols.append(f"interface {self._node_text(iface_name)}")
            elif node.type == "type_alias_declaration":
                type_name = self._first_child(node, "type_identifier")
                if type_name:
                    symbols.append(f"type {self._node_text(type_name)}")
            elif node.type == "enum_declaration":
                enum_name = self._first_child(node, "identifier")
                if enum_name:
                    symbols.append(f"enum {self._node_text(enum_name)}")
            elif node.type in {"lexical_declaration", "variable_declaration"}:
                for decl in node.children:
                    if decl.type == "variable_declarator":
                        var_name = self._first_child(decl, "identifier")
                        fn_val = self._first_child(decl, "arrow_function", "function_expression")
                        if var_name and fn_val:
                            params = self._first_child(fn_val, "formal_parameters")
                            p_text = self._compact_params(self._node_text(params) or "()")
                            symbols.append(f"const {self._node_text(var_name)} = {p_text} => ...")

            if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                break

        return imports, refs, symbols

    # ── Go extraction ───────────────────────────────────────────────────

    def _extract_go(self, root: "_ts.Node") -> tuple[list[str], list[str], list[str]]:
        imports: list[str] = []
        refs: list[str] = []
        symbols: list[str] = []

        for node in root.children:
            if node.type == "import_declaration":
                specs: list["_ts.Node"] = []
                spec_list = self._first_child(node, "import_spec_list")
                if spec_list:
                    specs.extend(c for c in spec_list.children if c.type == "import_spec")
                else:
                    single = self._first_child(node, "import_spec")
                    if single:
                        specs.append(single)
                for spec in specs:
                    lit = self._first_child(spec, "interpreted_string_literal")
                    if lit:
                        pkg = self._strip_quotes(self._node_text(lit))
                        imports.append(f'import "{pkg}"')
                        refs.append(pkg)
            elif node.type == "type_declaration":
                for spec in node.children:
                    if spec.type == "type_spec":
                        t_name = self._first_child(spec, "type_identifier")
                        if t_name:
                            kind = ""
                            if self._first_child(spec, "struct_type"):
                                kind = " struct"
                            elif self._first_child(spec, "interface_type"):
                                kind = " interface"
                            symbols.append(f"type {self._node_text(t_name)}{kind}")
            elif node.type == "function_declaration":
                fn_name = self._first_child(node, "identifier")
                params = self._first_child(node, "parameter_list")
                if fn_name:
                    ret = self._go_return_type(node, params)
                    sig = f"func {self._node_text(fn_name)}{self._compact_params(self._node_text(params) or '()')}"
                    if ret:
                        sig += f" {ret}"
                    symbols.append(sig)
            elif node.type == "method_declaration":
                param_lists = [c for c in node.children if c.type == "parameter_list"]
                m_name = self._first_child(node, "field_identifier")
                if m_name and len(param_lists) >= 2:
                    recv = self._compact_params(self._node_text(param_lists[0]))
                    params = self._compact_params(self._node_text(param_lists[1]))
                    ret = self._go_return_type(node, param_lists[1])
                    sig = f"func {recv} {self._node_text(m_name)}{params}"
                    if ret:
                        sig += f" {ret}"
                    symbols.append(sig)

            if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                break

        return imports, refs, symbols

    def _go_return_type(self, node: "_ts.Node", after_params: "_ts.Node | None") -> str:
        if after_params is None:
            return ""
        seen_params = False
        for child in node.children:
            if child == after_params:
                seen_params = True
                continue
            if seen_params and child.type != "block":
                text = " ".join(self._node_text(child).split())
                return text if len(text) <= 40 else "..."
        return ""

    # ── Rust extraction ─────────────────────────────────────────────────

    def _extract_rust(self, root: "_ts.Node") -> tuple[list[str], list[str], list[str]]:
        imports: list[str] = []
        refs: list[str] = []
        symbols: list[str] = []

        for node in root.children:
            if node.type == "use_declaration":
                use_text = self._node_text(node).rstrip(";")
                imports.append(use_text)
                parts = [p for p in use_text.replace("use ", "").split("::") if p and p != "crate" and p != "self"]
                if parts:
                    refs.append(parts[0].split("{")[0].strip())
                    if len(parts) > 1:
                        refs.append(parts[1].split("{")[0].strip())
            elif node.type == "mod_item":
                mod_name = self._first_child(node, "identifier")
                if mod_name:
                    name = self._node_text(mod_name)
                    symbols.append(f"mod {name}")
                    if self._first_child(node, "declaration_list") is None:
                        refs.append(name)
            elif node.type == "struct_item":
                s_name = self._first_child(node, "type_identifier")
                if s_name:
                    symbols.append(f"struct {self._node_text(s_name)}")
            elif node.type == "enum_item":
                e_name = self._first_child(node, "type_identifier")
                if e_name:
                    symbols.append(f"enum {self._node_text(e_name)}")
            elif node.type == "trait_item":
                t_name = self._first_child(node, "type_identifier")
                if t_name:
                    symbols.append(f"trait {self._node_text(t_name)}")
            elif node.type == "type_item":
                t_name = self._first_child(node, "type_identifier")
                if t_name:
                    symbols.append(f"type {self._node_text(t_name)}")
            elif node.type == "impl_item":
                header = self._node_text(node).split("{", 1)[0].strip()
                symbols.append(header)
                body = self._first_child(node, "declaration_list")
                if body:
                    for member in body.children:
                        if member.type in {"function_item", "function_signature_item"}:
                            symbols.append(f"  {self._rust_fn_sig(member)}")
                        if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                            break
            elif node.type == "function_item":
                symbols.append(self._rust_fn_sig(node))

            if len(symbols) >= _MAX_SYMBOLS_PER_FILE:
                break

        return imports, refs, symbols

    def _rust_fn_sig(self, node: "_ts.Node") -> str:
        fn_name = self._first_child(node, "identifier")
        params = self._first_child(node, "parameters")
        mods = self._first_child(node, "function_modifiers")
        prefix = "async " if mods and "async" in self._node_text(mods) else ""
        name = self._node_text(fn_name) if fn_name else "fn"
        sig = f"{prefix}fn {name}{self._compact_params(self._node_text(params) or '()')}"
        seen_arrow = False
        for child in node.children:
            if not child.is_named and self._node_text(child) == "->":
                seen_arrow = True
                continue
            if seen_arrow and child.type != "block":
                ret = " ".join(self._node_text(child).split())
                sig += f" -> {ret if len(ret) <= 40 else '...'}"
                break
        return sig

    # ── Python extraction ───────────────────────────────────────────────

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
