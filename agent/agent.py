from __future__ import annotations
import json
from pathlib import Path
from typing import AsyncGenerator, Awaitable, Callable
from agent.events import AgentEvent , AgentEventType
from agent.presistence import SessionSnapshot
from agent.session import Session
from client.response import StreamEventType, TokenUsage, ToolCall, ToolResultMessage
from config.config import Config 
from prompts.system import create_loop_breaker_prompt
from tool.base import ConfirmationResponse, ToolConfirmation
from tool.register import create_default_registry

class Agent:
    def __init__(self , config : Config , confirmation_callback : Callable[[ToolConfirmation], Awaitable[bool | ConfirmationResponse] | bool | ConfirmationResponse] | None = None):
        self.config = config
        self.session = Session(self.config)
        self.session.approval_manager.confirmation_callback = confirmation_callback

    async def run(self , message : str) :
        if self.session.context_manager is None:
            await self.session.initialize()

        pre_run_snapshot = self.session.create_snapshot()

        await self.session.hook_system.trigger_before_agent(message)
        yield AgentEvent.agent_start(message)
        # add user messaged to context
        self.session.context_manager.add_user_message(message)

        final_response : str | None = None

        async for event in self._agentic_loop(pre_run_snapshot=pre_run_snapshot):
            yield event 

            if event.type == AgentEventType.TEXT_COMPLETE:
                final_response = event.data.get("content")

        await self.session.hook_system.trigger_after_agent(message , final_response)
        yield AgentEvent.agent_end(final_response)

    async def _agentic_loop(self, pre_run_snapshot: SessionSnapshot | None = None) -> AsyncGenerator[AgentEvent , None]:

        max_turns = self.config.max_turns
        mutation_snapshot_taken = False

        for turn_num in range(max_turns):
        
            self.session.increament_turn()
            response_text = ""

            if self.session.context_manager.needs_compression():
                summary , comp_usage =  await self.session.chat_compactor.compress(
                    self.session.context_manager
                )

                if summary:
                    self.session.context_manager.replace_with_summary(summary)
                    if comp_usage:
                        self.session.context_manager.add_usage(comp_usage)
                        self.session.context_manager.set_latest_usage(comp_usage)
                    
            tool_schemas = self.session.tool_registry.get_schema()
            tool_calls : list[ToolCall] = []
            usage : TokenUsage | None = None

            async for event in self.session.client.chat_completion(self.session.context_manager .get_messages(), tools = tool_schemas if tool_schemas else None ,stream=True):
                if event.type == StreamEventType.TEXT_DELTA:
                    content = event.text_delta.content
                    response_text += content
                    yield AgentEvent.text_delta(content)

                elif event.type == StreamEventType.TOOL_CALL_FINISH:
                    if event.tool_call:
                        tool_calls.append(event.tool_call)

                elif event.type == StreamEventType.MESSAGE_COMPLETE:
                    if event.usage:
                        usage = event.usage

                elif event.type == StreamEventType.ERROR:
                    yield AgentEvent.agent_error(event.error or "Unknown error occurred.")
            self.session.context_manager .add_assistant_message(
                response_text or None,
                [
                    {
                        "id":tc.call_id,
                        "type":"function",
                        "function":{
                            "name":tc.name,
                            "arguments":json.dumps(tc.arguments)
                        }
                    }
                    for tc in tool_calls
                ]
                if tool_calls
                else None
            )

            if response_text:
                yield AgentEvent.text_complete(response_text)
                self.session.loop_detector.record_action(
                    "response",
                    text=response_text,
                )

            if not tool_calls:
                if usage:
                    self.session.context_manager.set_latest_usage(usage)
                    self.session.context_manager.add_usage(usage)

                self.session.context_manager.prune_tool_output()
                return

            tool_call_results : list[ToolResultMessage] = []

            for tool_call in tool_calls:
                yield AgentEvent.tool_call_start(
                    tool_call.call_id,
                    tool_call.name,
                    tool_call.arguments
                )

                self.session.loop_detector.record_action(
                    "tool_call",
                    tool_name=tool_call.name,
                    args=tool_call.arguments,
                )

                tool_obj = self.session.tool_registry.get(tool_call.name)
                pending_undo = False
                if (
                    not mutation_snapshot_taken
                    and pre_run_snapshot is not None
                    and tool_obj is not None
                    and tool_obj.is_mutating(tool_call.arguments)
                ):
                    git_sha = await self.session.checkpoint_manager.create_snapshot(
                        f"pre-turn-{self.session.turn_count}"
                    )
                    pre_run_snapshot.git_commit_sha = git_sha
                    pending_undo = True

                result = await self.session.tool_registry.invoke(
                    tool_call.name,
                    tool_call.arguments,
                    self.config.cwd,
                    self.session.hook_system,
                    self.session.approval_manager
                )

                if pending_undo:
                    rejected = (
                        not result.success
                        and result.error is not None
                        and (
                            result.error.startswith("Operation rejected")
                            or result.error.startswith("User rejected")
                        )
                    )
                    if not rejected:
                        self.session.push_undo(pre_run_snapshot)
                        mutation_snapshot_taken = True

                yield AgentEvent.tool_call_complete(
                    tool_call.call_id,
                    tool_call.name,
                    result
                )

                tool_call_results.append(
                    ToolResultMessage(
                        tool_call_id = tool_call.call_id,
                        content=result.to_model_output(),
                        is_error=not result.success
                    )
                )

            for tool_result in tool_call_results:
                self.session.context_manager.add_tool_result(
                    tool_result.tool_call_id,
                    tool_result.content
                )

            loop_detection_error = self.session.loop_detector.check_for_loop()
            if loop_detection_error:
                loop_prompt = create_loop_breaker_prompt(loop_detection_error)
                self.session.context_manager.add_user_message(loop_prompt)

            if usage:
                self.session.context_manager.set_latest_usage(usage)
                self.session.context_manager.add_usage(usage)
                
            self.session.context_manager.prune_tool_output()

        yield AgentEvent.agent_error(f"Maximum turns ({max_turns}) reached")
    async def __aenter__(self) -> Agent:
        await self.session.initialize()
        return self 

    async def __aexit__(self , exc_type ,exc_value , exc_tb) -> None :
        if self.session and self.session.client:
            await self.session.client.close()
            await self.session.mcp_manager.shutdown()
            self.session = None