import asyncio
from typing import Any , AsyncGenerator
from openai import APIConnectionError, APIError, AsyncOpenAI, RateLimitError 
from config.config import Config
from client.response import TextDelta, TokenUsage , StreamEvent , StreamEventType, ToolCall, ToolCallDelta, parse_tool_call_arguments

class LLMClient:
    def __init__(self , config : Config) -> None:
        self._client : AsyncOpenAI | None = None
        self._max_retries : int = 3
        self.config = config

    def get_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key = self.config.api_key,
                base_url = self.config.base_url, # "https://openrouter.ai/api/v1"
            )
        return self._client

    async def close(self) -> None:
        if self._client:
            await self._client.close()
            self._client = None

    def _build_tools(self , tools : list[dict[str , Any]]):
        return [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get(
                        "parameters",
                        {
                            "type": "object",
                            "properties": {},
                        },
                    ),
                },
            }
            for tool in tools
        ]

    async def chat_completion(self , messages : list[dict[str,Any]] , tools : list[dict[str,Any]] | None = None, stream : bool = True) -> AsyncGenerator[StreamEvent , None]:


        client = self.get_client()
        
        kwargs = {
            "model": self.config.model_name,
            "messages": messages,
            "stream": stream,
            "temperature": self.config.temperature,
        }

        if tools:
            kwargs["tools"] = self._build_tools(tools)
            kwargs["tool_choice"] = "auto"
        for attempt in range(self._max_retries + 1):
            try:

                if stream:
                    async for event in self._stream_response(client , kwargs):
                        yield event

                else:
                    event = await self._non_stream_response(client , kwargs)
                    yield event
                return 
            except RateLimitError as e:
                if attempt < self._max_retries:
                    wait_time = 2**attempt
                    await asyncio.sleep(wait_time)
                else:
                    yield StreamEvent(
                        type = StreamEventType.ERROR,
                        error = f"Rate Limit Exceeded : {e}",
                    )
                    return
            except APIConnectionError as e:
                if attempt < self._max_retries:
                    wait_time = 2**attempt
                    await asyncio.sleep(wait_time)
                else:
                    yield StreamEvent(
                        type = StreamEventType.ERROR,
                        error = f"API Connection Error : {e}",
                    )
                return
            except APIError as e:
            
                yield StreamEvent(
                    type = StreamEventType.ERROR,
                    error = f"API Error : {e}",
                )
                return

            


    async def _stream_response(self , client : AsyncOpenAI , kwargs : dict[str,Any]) -> AsyncGenerator[StreamEvent , None]:

        response = await client.chat.completions.create(**kwargs)

        finish_reason : str | None = None 
        usage : TokenUsage | None = None
        tool_calls: dict[int, dict[str, Any]] = {}

        
        async for chunk in response:
            if hasattr(chunk , "usage") and chunk.usage:
                usage = TokenUsage(
                    prompt_tokens = chunk.usage.prompt_tokens,
                    completion_tokens = chunk.usage.completion_tokens,
                    total_tokens = chunk.usage.total_tokens,
                    cached_tokens = (
                        chunk.usage.prompt_tokens_details.cached_tokens
                        if chunk.usage.prompt_tokens_details
                        and chunk.usage.prompt_tokens_details.cached_tokens is not None
                        else 0
                    ),
                )
            if not chunk.choices:
                continue

            choice = chunk.choices[0]
            delta = choice.delta

            if choice.finish_reason:
                finish_reason = choice.finish_reason
            if delta.content:
                yield StreamEvent(
                    type = StreamEventType.TEXT_DELTA,
                    text_delta = TextDelta(content = delta.content)
                )

            if delta.tool_calls:
                for tool_call_delta in delta.tool_calls:
                    idx = tool_call_delta.index

                    if idx not in tool_calls:
                        tool_calls[idx] = {
                            "id" : tool_call_delta.id or "",
                            "name" : '',
                            "arguments":''

                        }

                    if tool_call_delta.id:
                        tool_calls[idx]["id"] = tool_call_delta.id

                    function = tool_call_delta.function
                    if function:
                        if function.name:
                            tool_calls[idx]["name"] = function.name
                            yield StreamEvent(
                                type=StreamEventType.TOOL_CALL_START,
                                tool_call_delta=ToolCallDelta(
                                    call_id=tool_calls[idx]["id"],
                                    name=tool_calls[idx]["name"],
                                )
                            )

                        if function.arguments:
                            tool_calls[idx]["arguments"] += function.arguments
                            yield StreamEvent(
                                type=StreamEventType.TOOL_CALL_DELTA,
                                tool_call_delta=ToolCallDelta(
                                    call_id=tool_calls[idx]["id"],
                                    name=tool_calls[idx]["name"],
                                    arguments_delta=function.arguments,
                                )
                            )

        for idx ,tc in tool_calls.items():
            yield StreamEvent(
                type = StreamEventType.TOOL_CALL_FINISH,
                tool_call=ToolCall(
                    call_id=tc['id'],
                    name=tc['name'],
                    arguments = parse_tool_call_arguments(tc['arguments']),

                )
            )

        yield StreamEvent(
            type = StreamEventType.MESSAGE_COMPLETE,
            finish_reason = finish_reason,
            usage = usage,
        )



    async def _non_stream_response(self , client : AsyncOpenAI , kwargs : dict[str,Any]) -> StreamEvent:
        response = await client.chat.completions.create(**kwargs)
        if not response.choices:
            return StreamEvent(
                type=StreamEventType.ERROR,
                error="Empty response from model",
            )
        choice = response.choices[0]
        message = choice.message


        text_delta = None 
        if message.content:
            text_delta = TextDelta(content =message.content) 

        tool_calls : list[ToolCall] = []
        if message.tool_calls:
            for tc in message.tool_calls:
                tool_calls.append(
                    ToolCall(
                        call_id = tc.id,
                        name = tc.function.name,
                        arguments = parse_tool_call_arguments(tc.function.arguments)
                    )
                )


        usage = None
        if getattr(response, "usage", None):
            details = getattr(response.usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", None) if details else None
            usage = TokenUsage(
                prompt_tokens = response.usage.prompt_tokens,
                completion_tokens = response.usage.completion_tokens,
                total_tokens = response.usage.total_tokens,
                cached_tokens = cached if cached is not None else 0,
            )

        return StreamEvent(
            type = StreamEventType.MESSAGE_COMPLETE,
            text_delta = text_delta,
            finish_reason = choice.finish_reason,
            usage = usage

        )