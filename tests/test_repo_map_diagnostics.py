import asyncio
import tempfile
import unittest
from pathlib import Path

from config.config import Config
from context.manager import ContextManager
from context.repo_map import RepoMapGenerator
from tool.base import ToolInvocation
from tool.builtin.edit_file import EditTool
from tool.builtin.write_file import WriteFileTool
from tool.diagnostics import run_post_edit_diagnostics
from utils.text import count_tokens


class RepoMapTests(unittest.TestCase):
    def test_map_ranks_imported_modules_and_omits_defaults_and_generated_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            (workspace / "app.py").write_text(
                "from core import run\n\ndef start():\n    return run(1)\n",
                encoding="utf-8",
            )
            (workspace / "core.py").write_text(
                "class Runner:\n"
                "    def execute(self, value: int = 987654) -> bool:\n"
                "        return bool(value)\n\n"
                "def run(value: int = 987654) -> bool:\n"
                "    return bool(value)\n",
                encoding="utf-8",
            )
            (workspace / "orphan.py").write_text(
                "def unused():\n    pass\n",
                encoding="utf-8",
            )
            generated = workspace / ".venv"
            generated.mkdir()
            (generated / "ignored.py").write_text(
                "def ignored():\n    pass\n",
                encoding="utf-8",
            )

            repo_map = RepoMapGenerator(
                workspace,
                model_name="gpt-4",
                token_budget=300,
            ).generate()

            self.assertLess(repo_map.index("core.py"), repo_map.index("app.py"))
            self.assertIn("class Runner", repo_map)
            self.assertIn("def execute(self, value: int=...) -> bool", repo_map)
            self.assertIn("from core import run", repo_map)
            self.assertNotIn("987654", repo_map)
            self.assertNotIn("ignored.py", repo_map)
            self.assertLessEqual(count_tokens(repo_map, "gpt-4"), 300)

    def test_repo_map_supports_js_ts_go_and_rust(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            (workspace / "core.ts").write_text(
                "export interface User { id: string; }\n"
                "export class AuthService {\n"
                "  verify(token: string): boolean { return true; }\n"
                "}\n",
                encoding="utf-8",
            )
            (workspace / "app.ts").write_text(
                'import { AuthService } from "./core";\n'
                "export function bootstrap(): void {}\n",
                encoding="utf-8",
            )
            (workspace / "helper.js").write_text(
                'import { AuthService } from "./core";\n'
                "export async function runHelper(x) { return x; }\n",
                encoding="utf-8",
            )
            (workspace / "server.go").write_text(
                'package main\nimport "fmt"\n'
                "type Handler interface { Serve() }\n"
                "type Server struct { Port int }\n"
                "func (s *Server) Start() error { return nil }\n"
                "func NewServer(port int) *Server { return nil }\n",
                encoding="utf-8",
            )
            (workspace / "lib.rs").write_text(
                "use crate::engine::Runner;\n"
                "pub struct Config { pub port: u16 }\n"
                "pub trait Startable { fn start(&self); }\n"
                "impl Startable for Config { fn start(&self) {} }\n"
                "pub async fn init() {}\n",
                encoding="utf-8",
            )

            repo_map = RepoMapGenerator(
                workspace,
                model_name="gpt-4",
                token_budget=1800,
            ).generate()

            # core.ts is imported by both app.ts and helper.js so it ranks first
            self.assertLess(repo_map.index("core.ts"), repo_map.index("app.ts"))
            self.assertIn("interface User", repo_map)
            self.assertIn("class AuthService", repo_map)
            self.assertIn("function bootstrap()", repo_map)
            self.assertIn("async function runHelper(x)", repo_map)
            self.assertIn("type Handler interface", repo_map)
            self.assertIn("type Server struct", repo_map)
            self.assertIn("func (s *Server) Start() error", repo_map)
            self.assertIn("struct Config", repo_map)
            self.assertIn("trait Startable", repo_map)
            self.assertIn("async fn init()", repo_map)

    def test_repo_map_is_injected_into_context_system_prompt(self) -> None:
        context = ContextManager(
            Config(),
            user_memory=None,
            tools=[],
            repo_map="- main.py: def main()",
        )
        prompt = context.get_messages()[0]["content"]
        self.assertIn("# Repository Map", prompt)
        self.assertIn("main.py: def main()", prompt)


class DiagnosticsTests(unittest.TestCase):
    def test_compile_check_reports_syntax_error_line(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "broken.py"
            path.write_text("def broken(:\n    pass\n", encoding="utf-8")
            diagnostics = run_post_edit_diagnostics(path)
            self.assertEqual(len(diagnostics), 1)
            self.assertTrue(diagnostics[0].startswith("broken.py:1:"))

    def test_write_and_edit_append_python_diagnostics(self) -> None:
        async def run_test():
            with tempfile.TemporaryDirectory() as root:
                workspace = Path(root)
                config = Config(cwd=workspace)
                write_result = await WriteFileTool(config).execute(
                    ToolInvocation(
                        {"path": "new.py", "content": "def broken(:\n"},
                        workspace,
                    )
                )
                (workspace / "existing.py").write_text(
                    "value = 1\n",
                    encoding="utf-8",
                )
                edit_result = await EditTool(config).execute(
                    ToolInvocation(
                        {
                            "path": "existing.py",
                            "old_string": "1",
                            "new_string": "(",
                        },
                        workspace,
                    )
                )

                self.assertTrue(write_result.success)
                self.assertIn("[Diagnostics]", write_result.output)
                self.assertTrue(write_result.metadata["diagnostics"])
                self.assertTrue(edit_result.success)
                self.assertIn("[Diagnostics]", edit_result.output)

        asyncio.run(run_test())

    def test_unsupported_files_are_not_checked(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "notes.txt"
            path.write_text("this is plain text {{{", encoding="utf-8")
            self.assertEqual(run_post_edit_diagnostics(path), [])

    def test_multilanguage_diagnostics_js_ts_go_rust(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)

            valid_cases = {
                "ok.js": "export function add(a, b) { return a + b; }\n",
                "ok.ts": "export const greet = (name: string): string => name;\n",
                "ok.tsx": "export function App() { return <div>ok</div>; }\n",
                "ok.go": "package main\nfunc main() {}\n",
                "ok.rs": "pub fn main() { let x = 1; }\n",
            }
            for fname, content in valid_cases.items():
                p = workspace / fname
                p.write_text(content, encoding="utf-8")
                self.assertEqual(run_post_edit_diagnostics(p), [], f"Unexpected diagnostics for {fname}")

            broken_cases = {
                "bad.js": "export function add(a, { return a; }\n",
                "bad.ts": "const x: number = ;\n",
                "bad.tsx": "export function App() { return <div><span></div>; }\n",
                "bad.go": "package main\nfunc main( {\n",
                "bad.rs": "pub fn main( { let x = ;\n",
            }
            for fname, content in broken_cases.items():
                p = workspace / fname
                p.write_text(content, encoding="utf-8")
                diags = run_post_edit_diagnostics(p)
                self.assertTrue(diags, f"Expected diagnostics for {fname}")
                self.assertTrue(diags[0].startswith(f"{fname}:"))


if __name__ == "__main__":
    unittest.main()
