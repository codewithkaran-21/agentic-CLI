import asyncio
from ddgs import DDGS
from pydantic import BaseModel , Field
from tool.base import Tool, ToolInvocation, ToolKind, ToolResult


class WebSearchParams(BaseModel):
    query : str = Field(..., description = "Search query")
    max_results  : int = Field(
        10,
        ge=1,
        le=20,
        description = "Maximum results to return (default 10)"
    ) 


class WebSearchTool(Tool):

    name = "web_search"
    description = "Search the web using DuckDuckGo and return relevant results."
    kind = ToolKind.NETWORK
    schema = WebSearchParams


    async def execute(self , invocation : ToolInvocation) -> ToolResult:
        params = WebSearchParams(**invocation.params)
        try:
            results = await asyncio.to_thread(
                DDGS().text,
                params.query,
                region="us-en",
                safesearch="off",
                timelimit="y",
                max_results=params.max_results,
                backend="auto",
            )
        except Exception as e:
            return ToolResult.error_result(f"Search failed: {e}")

        if not results:
            return ToolResult.error_result(f"No results for: {params.query}",
                                           metadata = {
                                               "results":0,
                                           })

        output_lines = [f"Search results for: {params.query}"]

        for i , result in enumerate(results,start=1):
            output_lines.append(f"{i}. Title: {result["title"]}")
            output_lines.append(f"   URL: {result['href']}")
            if result.get('body'):
                output_lines.append(f"   Snippet: {result['body']}")

            output_lines.append("")

        return ToolResult.success_result(
            "\n".join(output_lines),
            metadata = { 
                'results' : len(results)
            }
        )
