from __future__ import annotations

from pathlib import Path

from evals.runner import format_markdown_report, load_tasks, run_eval_suite, save_report


def test_load_tasks_filtering() -> None:
    all_tasks = load_tasks()
    assert len(all_tasks) >= 10

    filtered = load_tasks(task_ids=["bugfix_off_by_one", "shell_test_and_fix"])
    assert [t.id for t in filtered] == ["bugfix_off_by_one", "shell_test_and_fix"]

    limited = load_tasks(limit=3)
    assert len(limited) == 3


async def test_eval_suite_mock_mode_passes_all_tasks(tmp_path: Path) -> None:
    report = await run_eval_suite(mode="mock")
    assert report.summary.total_tasks >= 10
    assert report.summary.passed_tasks == report.summary.total_tasks
    assert report.summary.pass_rate == 1.0
    assert report.summary.tool_error_rate == 0.0
    assert report.summary.total_tokens > 0
    assert "bugfix" in report.summary.by_category

    md = format_markdown_report(report)
    assert "Agentic-CLI Evaluation Scorecard" in md
    assert "100.0%" in md

    json_path, md_path = save_report(report, tmp_path / "results")
    assert json_path.is_file() and md_path.is_file()
