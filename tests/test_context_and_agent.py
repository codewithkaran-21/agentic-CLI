from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from agent.agent import Agent
from agent.events import AgentEventType
from client.llm_client import LLMClient
from client.response import StreamEvent, StreamEventType, TextDelta, TokenUsage, ToolCall
from config.config import ApprovalPolicy, Config
from context.compaction import ChatCompactor
from context.loop_detector import LoopDetector
from context.manager import ContextManager
from main import CLI
from tool.base import ConfirmationResponse, ToolConfirmation
from ui.tui import TUI


def test_loop_detector_exact_and_cycle() -> None:
    ld = LoopDetector()
    for _ in range(3):
        ld.record_action("tool_call", tool_name="read_file", args={"path": "a.py"})
    assert ld.check_for_loop() is not None

    ld.clear()
    for _ in range(2):
        ld.record_action("tool_call", tool_name="read_file", args={"path": "a.py"})
        ld.record_action("tool_call", tool_name="grep", args={"pattern": "foo"})
    assert ld.check_for_loop() is not None


def test_context_manager_pruning_and_compression_check(test_config: Config) -> None:
    cm = ContextManager(test_config, None, None)
    assert not cm.needs_compression()

    cm.set_latest_usage(TokenUsage(total_tokens=int(test_config.context_window * 0.85)))
    assert cm.needs_compression()

    cm.add_user_message("u1")
    cm.add_tool_result("tc1", "word " * 65_000)
    cm.add_assistant_message("a1")
    cm.add_user_message("u2")
    cm.add_tool_result("tc2", "recent result")

    pruned = cm.prune_tool_output()
    assert pruned == 1
    assert cm._messages[0].content == "u1"
    assert cm._messages[1].content == "[Old tool result content cleared]"
    assert cm._messages[1].pruned_at is not None
    assert cm._messages[2].content == "a1"


def test_compaction_formatting_preserves_all_roles(test_config: Config) -> None:
    comp = ChatCompactor(LLMClient(test_config))
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "first user msg"},
        {"role": "assistant", "content": "checking", "tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "file body"},
        {"role": "user", "content": "second user msg"},
    ]
    formatted = comp._format_history_for_compaction(messages)
    assert "first user msg" in formatted
    assert "read_file" in formatted
    assert "file body" in formatted
    assert "second user msg" in formatted


async def test_agent_loop_undo_redo_and_feedback(
    tmp_workspace: Path, test_config: Config, data_dir: Path
) -> None:
    target = tmp_workspace / "main_mod.py"
    target.write_text("val = 1\n", encoding="utf-8")

    call_idx = 0

    async def fake_chat(messages, tools=None, stream=True):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            yield StreamEvent(
                type=StreamEventType.TOOL_CALL_FINISH,
                tool_call=ToolCall(
                    call_id="tc1",
                    name="edit",
                    arguments={"path": "main_mod.py", "old_string": "val = 1", "new_string": "val = 2"},
                ),
            )
            yield StreamEvent(type=StreamEventType.MESSAGE_COMPLETE, finish_reason="tool_calls", usage=TokenUsage(10, 5, 15, 0))
        else:
            yield StreamEvent(type=StreamEventType.TEXT_DELTA, text_delta=TextDelta("Done"))
            yield StreamEvent(type=StreamEventType.MESSAGE_COMPLETE, finish_reason="stop", usage=TokenUsage(20, 3, 23, 0))

    async with Agent(test_config) as agent:
        cli = CLI(test_config)
        cli.agent = agent
        with patch.object(agent.session.client, "chat_completion", side_effect=fake_chat):
            events = [ev async for ev in agent.run("Update val to 2")]

        assert any(e.type == AgentEventType.TEXT_COMPLETE and e.data["content"] == "Done" for e in events)
        assert target.read_text(encoding="utf-8") == "val = 2\n"
        assert agent.session.context_manager.total_usage.total_tokens == 38

        assert await cli._handle_command("/undo") is True
        assert target.read_text(encoding="utf-8") == "val = 1\n"
        assert agent.session.context_manager.message_count == 0

        assert await cli._handle_command("/redo") is True
        assert target.read_text(encoding="utf-8") == "val = 2\n"
        assert agent.session.context_manager.message_count == 4


def test_tui_confirmation_prompt_variants(test_config: Config) -> None:
    tui = TUI(test_config)
    conf = ToolConfirmation("edit", {}, "Edit file")

    with patch.object(tui.console, "input", side_effect=["y"]):
        assert tui.handle_confirmation(conf) == ConfirmationResponse(approved=True)
    with patch.object(tui.console, "input", side_effect=["n"]):
        assert tui.handle_confirmation(conf) == ConfirmationResponse(approved=False, reason=None)
    with patch.object(tui.console, "input", side_effect=["f", "Add type hints"]):
        assert tui.handle_confirmation(conf) == ConfirmationResponse(approved=False, reason="Add type hints")
    with patch.object(tui.console, "input", side_effect=["Do not touch tests"]):
        assert tui.handle_confirmation(conf) == ConfirmationResponse(approved=False, reason="Do not touch tests")
