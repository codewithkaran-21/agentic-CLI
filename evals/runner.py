from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch

import click
from rich.console import Console
from rich.table import Table

from agent.agent import Agent
from agent.events import AgentEventType
from client.response import StreamEvent, StreamEventType, TextDelta, TokenUsage, ToolCall
from config.config import ApprovalPolicy, Config
from config.loader import load_config
from evals.schema import EvalSuiteReport, EvalSuiteSummary, EvalTask, EvalTaskResult

DEFAULT_TASKS_PATH = Path(__file__).parent / "tasks.json"
DEFAULT_RESULTS_DIR = Path(__file__).parent / "results"


def load_tasks(
    tasks_path: Path = DEFAULT_TASKS_PATH,
    task_ids: list[str] | None = None,
    limit: int | None = None,
) -> list[EvalTask]:
    raw = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks = [EvalTask.from_dict(item) for item in raw]

    if task_ids:
        wanted = set(task_ids)
        tasks = [t for t in tasks if t.id in wanted]

    if limit is not None and limit > 0:
        tasks = tasks[:limit]

    return tasks


def _make_mock_chat_completion(task: EvalTask):
    turn_index = 0

    async def mock_chat_completion(messages: list[dict[str, Any]], tools=None, stream: bool = True):
        nonlocal turn_index
        if turn_index < len(task.mock_turns):
            step = task.mock_turns[turn_index]
        else:
            step = {"text": "Completed."}
        turn_index += 1

        prompt_toks = 120 + len(messages) * 40
        cached_toks = 80 if turn_index > 1 else 0

        if "tool_calls" in step:
            for idx, tc in enumerate(step["tool_calls"], start=1):
                yield StreamEvent(
                    type=StreamEventType.TOOL_CALL_FINISH,
                    tool_call=ToolCall(
                        call_id=f"{task.id}_t{turn_index}_{idx}",
                        name=tc["name"],
                        arguments=tc.get("arguments", {}),
                    ),
                )
            yield StreamEvent(
                type=StreamEventType.MESSAGE_COMPLETE,
                finish_reason="tool_calls",
                usage=TokenUsage(
                    prompt_tokens=prompt_toks,
                    completion_tokens=35,
                    total_tokens=prompt_toks + 35,
                    cached_tokens=cached_toks,
                ),
            )
            return

        text = step.get("text", "Done.")
        yield StreamEvent(type=StreamEventType.TEXT_DELTA, text_delta=TextDelta(content=text))
        yield StreamEvent(
            type=StreamEventType.MESSAGE_COMPLETE,
            finish_reason="stop",
            usage=TokenUsage(
                prompt_tokens=prompt_toks,
                completion_tokens=18,
                total_tokens=prompt_toks + 18,
                cached_tokens=cached_toks,
            ),
        )

    return mock_chat_completion


async def _run_verify_command(command: str, cwd: Path, timeout_sec: int) -> tuple[int, str]:
    normalized = command.strip()
    if normalized.startswith("python "):
        normalized = f'"{sys.executable}" {normalized[7:]}'

    process = await asyncio.create_subprocess_shell(
        normalized,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        cwd=str(cwd),
    )
    try:
        stdout_data, _ = await asyncio.wait_for(process.communicate(), timeout=timeout_sec)
        return process.returncode or 0, stdout_data.decode("utf-8", errors="replace").strip()
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return -1, f"Verification timed out after {timeout_sec}s"


async def evaluate_task(
    task: EvalTask,
    mode: str = "mock",
    model_override: str | None = None,
) -> EvalTaskResult:
    start_time = time.perf_counter()

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        ws = root / "workspace"
        ws.mkdir()
        eval_data_dir = root / "data"
        eval_data_dir.mkdir()

        for rel_path, content in task.files.items():
            target = ws / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        if mode == "live":
            cfg = load_config(cwd=ws)
            cfg.approval_policy = ApprovalPolicy.YOLO
            cfg.hooks_enabled = False
            cfg.max_turns = task.max_turns
            cfg.mcp_servers = {}
        else:
            cfg = Config(
                cwd=ws,
                approval_policy=ApprovalPolicy.YOLO,
                hooks_enabled=False,
                max_turns=task.max_turns,
            )

        if model_override:
            cfg.model_name = model_override

        tool_calls = 0
        tool_errors = 0
        agent_error: str | None = None
        turns = 0
        usage = TokenUsage()

        with (
            patch("agent.checkpoints.get_data_dir", return_value=eval_data_dir),
            patch("agent.presistence.get_data_dir", return_value=eval_data_dir),
            patch("agent.session.get_data_dir", return_value=eval_data_dir),
            patch("tool.builtin.memory.get_data_dir", return_value=eval_data_dir),
        ):
            try:
                async with Agent(cfg) as agent:
                    if mode == "mock":
                        with patch.object(
                            agent.session.client,
                            "chat_completion",
                            side_effect=_make_mock_chat_completion(task),
                        ):
                            async for event in agent.run(task.prompt):
                                if event.type == AgentEventType.TOOL_CALL_START:
                                    tool_calls += 1
                                elif event.type == AgentEventType.TOOL_CALL_FINISH:
                                    if not event.data.get("success", False):
                                        tool_errors += 1
                                elif event.type == AgentEventType.AGENT_ERROR:
                                    agent_error = event.data.get("error")
                    else:
                        async for event in agent.run(task.prompt):
                            if event.type == AgentEventType.TOOL_CALL_START:
                                tool_calls += 1
                            elif event.type == AgentEventType.TOOL_CALL_FINISH:
                                if not event.data.get("success", False):
                                    tool_errors += 1
                            elif event.type == AgentEventType.AGENT_ERROR:
                                agent_error = event.data.get("error")

                    turns = agent.session.turn_count
                    if agent.session.context_manager:
                        usage = agent.session.context_manager.total_usage
            except Exception as exc:
                agent_error = str(exc)

        verify_exit, verify_out = await _run_verify_command(
            task.verify_command, ws, task.timeout_sec
        )
        wall_time = round(time.perf_counter() - start_time, 3)

        return EvalTaskResult(
            task_id=task.id,
            category=task.category,
            difficulty=task.difficulty,
            passed=(verify_exit == 0 and agent_error is None),
            turns=turns,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cached_tokens=usage.cached_tokens,
            total_tokens=usage.total_tokens,
            tool_calls=tool_calls,
            tool_errors=tool_errors,
            wall_time_sec=wall_time,
            verify_exit_code=verify_exit,
            verify_output=verify_out,
            agent_error=agent_error,
        )


def build_report(results: list[EvalTaskResult], mode: str, model: str) -> EvalSuiteReport:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    total_turns = sum(r.turns for r in results)
    total_time = sum(r.wall_time_sec for r in results)
    total_prompt_tokens = sum(r.prompt_tokens for r in results)
    total_cached_tokens = sum(r.cached_tokens for r in results)
    total_tokens = sum(r.total_tokens for r in results)
    total_tool_calls = sum(r.tool_calls for r in results)
    total_tool_errors = sum(r.tool_errors for r in results)

    cat_groups: dict[str, list[EvalTaskResult]] = defaultdict(list)
    for r in results:
        cat_groups[r.category].append(r)

    by_category: dict[str, dict[str, Any]] = {}
    for cat, items in sorted(cat_groups.items()):
        cat_passed = sum(1 for i in items if i.passed)
        by_category[cat] = {
            "total": len(items),
            "passed": cat_passed,
            "pass_rate": round(cat_passed / len(items), 4),
            "avg_turns": round(sum(i.turns for i in items) / len(items), 2),
        }

    summary = EvalSuiteSummary(
        mode=mode,
        model=model,
        total_tasks=total,
        passed_tasks=passed,
        pass_rate=round(passed / total, 4) if total else 0.0,
        avg_turns=round(total_turns / total, 2) if total else 0.0,
        avg_wall_time_sec=round(total_time / total, 3) if total else 0.0,
        total_tokens=total_tokens,
        avg_tokens_per_task=round(total_tokens / total, 1) if total else 0.0,
        cache_hit_rate=round(total_cached_tokens / total_prompt_tokens, 4) if total_prompt_tokens else 0.0,
        total_tool_calls=total_tool_calls,
        total_tool_errors=total_tool_errors,
        tool_error_rate=round(total_tool_errors / total_tool_calls, 4) if total_tool_calls else 0.0,
        by_category=by_category,
    )

    return EvalSuiteReport(
        timestamp=datetime.now(timezone.utc).isoformat(),
        summary=summary,
        results=results,
    )


def format_markdown_report(report: EvalSuiteReport) -> str:
    s = report.summary
    lines = [
        "# Agentic-CLI Evaluation Scorecard",
        "",
        f"- **Timestamp (UTC):** {report.timestamp}",
        f"- **Mode:** `{s.mode}`",
        f"- **Model:** `{s.model}`",
        f"- **Pass@1 Rate:** **{s.passed_tasks}/{s.total_tasks} ({s.pass_rate * 100:.1f}%)**",
        f"- **Avg Turns / Task:** {s.avg_turns}",
        f"- **Avg Latency / Task:** {s.avg_wall_time_sec}s",
        f"- **Total Tokens:** {s.total_tokens} (avg {s.avg_tokens_per_task}/task, cache hit {s.cache_hit_rate * 100:.1f}%)",
        f"- **Tool Calls / Errors:** {s.total_tool_calls} calls, {s.total_tool_errors} errors ({s.tool_error_rate * 100:.1f}%)",
        "",
        "## Task Results",
        "",
        "| Task | Category | Difficulty | Status | Turns | Tokens | Tools (Err) | Time (s) |",
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
    ]

    for r in report.results:
        status = "PASS" if r.passed else "FAIL"
        lines.append(
            f"| `{r.task_id}` | {r.category} | {r.difficulty} | {status} | "
            f"{r.turns} | {r.total_tokens} | {r.tool_calls} ({r.tool_errors}) | {r.wall_time_sec} |"
        )

    return "\n".join(lines) + "\n"


def save_report(report: EvalSuiteReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "latest.json"
    md_path = output_dir / "latest.md"
    json_path.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    md_path.write_text(format_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def print_report(report: EvalSuiteReport, console: Console | None = None) -> None:
    con = console or Console()
    s = report.summary

    table = Table(title=f"Eval Benchmark ({s.mode} | {s.model})")
    table.add_column("Task", style="cyan")
    table.add_column("Category")
    table.add_column("Status")
    table.add_column("Turns", justify="right")
    table.add_column("Tokens", justify="right")
    table.add_column("Tools (Err)", justify="right")
    table.add_column("Time (s)", justify="right")

    for r in report.results:
        status = "[green]PASS[/green]" if r.passed else "[red]FAIL[/red]"
        table.add_row(
            r.task_id,
            r.category,
            status,
            str(r.turns),
            str(r.total_tokens),
            f"{r.tool_calls} ({r.tool_errors})",
            f"{r.wall_time_sec:.2f}",
        )

    con.print(table)
    con.print(
        f"\n[bold]Summary:[/bold] {s.passed_tasks}/{s.total_tasks} passed "
        f"({s.pass_rate * 100:.1f}%) | avg_turns={s.avg_turns} | "
        f"avg_tokens={s.avg_tokens_per_task} | tool_error_rate={s.tool_error_rate * 100:.1f}%"
    )


async def run_eval_suite(
    mode: str = "mock",
    tasks_path: Path = DEFAULT_TASKS_PATH,
    task_ids: list[str] | None = None,
    limit: int | None = None,
    model_override: str | None = None,
) -> EvalSuiteReport:
    tasks = load_tasks(tasks_path=tasks_path, task_ids=task_ids, limit=limit)
    results = []
    for task in tasks:
        results.append(await evaluate_task(task, mode=mode, model_override=model_override))

    if model_override:
        model_label = model_override
    elif mode == "mock":
        model_label = "mock-scripted"
    else:
        model_label = load_config().model_name

    return build_report(results, mode=mode, model=model_label)


@click.command()
@click.option("--mode", type=click.Choice(["mock", "live"]), default="mock", show_default=True)
@click.option("--task", "task_ids", multiple=True, help="Run specific task ID(s)")
@click.option("--limit", type=int, default=None, help="Maximum number of tasks to run")
@click.option("--model", "model_override", default=None, help="Override model name")
@click.option(
    "--tasks-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=DEFAULT_TASKS_PATH,
)
@click.option(
    "--output-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=DEFAULT_RESULTS_DIR,
)
def main(
    mode: str,
    task_ids: tuple[str, ...],
    limit: int | None,
    model_override: str | None,
    tasks_file: Path,
    output_dir: Path,
) -> None:
    if mode == "live":
        cfg = load_config()
        errors = cfg.validate()
        if errors:
            for err in errors:
                click.echo(f"Configuration error: {err}", err=True)
            sys.exit(1)

    report = asyncio.run(
        run_eval_suite(
            mode=mode,
            tasks_path=tasks_file,
            task_ids=list(task_ids) if task_ids else None,
            limit=limit,
            model_override=model_override,
        )
    )
    print_report(report)
    json_path, md_path = save_report(report, output_dir)
    click.echo(f"Saved JSON report: {json_path}")
    click.echo(f"Saved Markdown scorecard: {md_path}")

    if report.summary.passed_tasks < report.summary.total_tasks:
        sys.exit(1)


if __name__ == "__main__":
    main()
