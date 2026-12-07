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

    def test_non_python_files_are_not_checked(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "example.ts"
            path.write_text("this is not TypeScript", encoding="utf-8")
            self.assertEqual(run_post_edit_diagnostics(path), [])


if __name__ == "__main__":
    unittest.main()
