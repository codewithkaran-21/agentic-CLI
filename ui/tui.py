from pathlib import Path
import re
from typing import Any , Tuple
from rich import box
# from rich.prompt import prom
from rich.markdown import Markdown
from rich.console import Console 
from rich.theme import Theme
from rich.rule import Rule
from rich.text import Text
from rich.console import Group
from rich.syntax import Syntax
from rich.panel import Panel
from rich.table import Table
from rich.theme import Theme
from config.config import Config
from tool.base import ConfirmationResponse, ToolConfirmation
from utils.paths import display_path_rel_to_cwd
from utils.text import truncate_text

AGENT_THEME = Theme({
    "info": "cyan",
    "warning": "yellow",
    "error": "bright_red",
    "success": "green",
    "dim": "dim",
    "muted": "grey50",
    "border": "grey35",
    "highlight": "bold cyan",
    "user": "bright_blue bold",
    "assistant": "bright_white",
    "tool": "bright_magenta bold",
    "tool.read": "cyan",
    "tool.write": "yellow",
    "tool.shell": "magenta",
    "tool.network": "bright_blue",
    "tool.memory": "green",
    "tool.mcp": "bold cyan",
})

SLASH_COMMANDS = [
    ("/help", "Show all available slash commands"),
    ("/commands", "Show all available slash commands"),
    ("/exit, /quit", "Exit the agent"),
    ("/clear", "Clear conversation history"),
    ("/config", "Show the current configuration"),
    ("/model <name>", "Change the model"),
    ("/approval <mode>", "Change the approval mode"),
    ("/stats", "Show session statistics"),
    ("/tools", "List available tools"),
    ("/mcp", "Show MCP server status"),
    ("/save", "Save the current session"),
    ("/checkpoint [name]", "Create a workspace & chat checkpoint"),
    ("/checkpoints", "List available checkpoints"),
    ("/restore <checkpoint_id>", "Restore workspace & chat from a checkpoint"),
    ("/undo", "Revert last turn's file & chat changes"),
    ("/redo", "Reapply the last undone turn"),
    ("/sessions", "List saved sessions"),
    ("/resume <session_id>", "Resume a saved session"),
]


_console : Console | None = None

def get_console() -> Console:
    global _console
    if _console is None:
        _console = Console(theme=AGENT_THEME,highlight=False)

    return _console

class TUI:
    def __init__(self ,  config : Config,  console : Console | None = None) -> None:
        self.console = console or get_console()
        self._assistant_strem_open = False
        self._tool_args_by_call_id : dict[str,dict[str , Any]] = {}
        self.config = config
        self.cwd = self.config.cwd
        self._max_block_tokens = 2500
    
    def begin_assistant(self) -> None:
        self.console.print()
        self.console.print(Rule(Text("Assistant",style="assistant")))
        self._assistant_strem_open = True

    def end_assistant(self) -> None:
        if self._assistant_strem_open:
            self.console.print()
            self._assistant_strem_open = False

    def stream_assistant_delta(self , content : str) -> None:
        self.console.print(content , end= "",markup=False)

    def print_conversation_history(
        self,
        messages: list[dict[str, Any]],
        redaction_count: int = 0,
    ) -> None:
        self.console.print(Rule(Text("Resumed conversation history", style="assistant")))
        if redaction_count:
            self.console.print(
                Text(
                    f"Redacted {redaction_count} historical secret value(s)",
                    style="warning",
                )
            )

        rendered = 0
        for message in messages:
            role = message.get("role")
            if role == "system":
                continue

            content = message.get("content")
            content = content if isinstance(content, str) else ""
            if role == "tool" and content:
                content = truncate_text(
                    content,
                    self.config.model_name,
                    self._max_block_tokens,
                    suffix="\n... [historical tool output truncated]",
                )

            body = []
            if content:
                body.append(Markdown(content))

            tool_calls = message.get("tool_calls")
            if role == "assistant" and isinstance(tool_calls, list):
                names = []
                for tool_call in tool_calls:
                    if not isinstance(tool_call, dict):
                        continue
                    function = tool_call.get("function")
                    name = function.get("name") if isinstance(function, dict) else None
                    if isinstance(name, str):
                        names.append(name)
                if names:
                    body.append(Text(f"Tool call(s): {', '.join(names)}", style="muted"))

            if not body:
                continue

            if role == "user":
                title, style = "You", "user"
            elif role == "assistant":
                title, style = "Assistant", "assistant"
            elif role == "tool":
                tool_id = message.get("tool_call_id")
                title = f"Tool result ({tool_id[:8]})" if isinstance(tool_id, str) else "Tool result"
                style = "tool.read"
            else:
                title, style = str(role or "Message").title(), "muted"

            renderable = Group(*body) if len(body) > 1 else body[0]
            self.console.print(
                Panel(
                    renderable,
                    title=title,
                    title_align="left",
                    border_style=style,
                    box=box.ROUNDED,
                    padding=(0, 1),
                )
            )
            rendered += 1

        if not rendered:
            self.console.print(Text("No saved conversation messages.", style="muted"))

    def _ordered_args(self , tool_name : str , args : dict[str,Any]) -> list[tuple]:
        _PREFERRED_ORDER = {
            "read_file" : ["path" , "offset","limit"],
            "write_file": ["path", "create_directories", "content"],
            "edit" : ["path","replace_all","old_string","new_string"],
            "shell":["command","timeout","cwd"],
            "list_dir":["path","include_hidden"],
            'grep' : ["path" , "case_insensitive" , "pattern"],
            "glob" : ["path","pattern"],
            "todos" : ["id", "action","content"],
            "memory" : ["action","key","value"]
            # "web_search" : ["query"]
        }

        preferred = _PREFERRED_ORDER.get(tool_name,[])
        ordered : list[tuple[str,Any]] = []
        seen = set()
        for key in preferred:
            if key in args:
                ordered.append((key , args[key]))
                seen.add(key)

        remaining_keys = set(args.keys() - seen)
        ordered.extend((key , args[key]) for key in remaining_keys)

        return ordered

    def _render_args_tab(self, tool_name : str , args : dict[str , Any]) -> Table:
        table = Table.grid(padding=(0,1))
        table.add_column(style="muted",justify="right",no_wrap=True)
        table.add_column(style="code",overflow="fold")

        for key , value in self._ordered_args(tool_name,args):
            if key in {'content','old_string','new_string'} and isinstance(value, str):
                line_count = len(value.splitlines()) or 0 
                byte_count = len(value.encode("utf-8", errors="replace"))
                value = f"<{line_count} lines • {byte_count} bytes>"

            table.add_row(key, str(value))

        return table

    def tool_call_start(self,call_id:str,name:str,tool_kind:str,arguments:dict[str,Any]) -> None:
        self._tool_args_by_call_id[call_id] = arguments
        border_style = f"tool.{tool_kind}" if tool_kind else "tool"

        title = Text.assemble(
            ("⏺ ", "muted"),
            (name, "tool"),
            ("  ", "muted"),
            (f"#{call_id[:8]}", "muted"),
        )

        display_args = dict(arguments)
        for key in ("path", "cwd"):
            val = display_args.get(key)
            if isinstance(val, str) and self.cwd:
                display_args[key] = str(display_path_rel_to_cwd(val, self.cwd))

        panel = Panel(
            (
                self._render_args_tab(name, display_args)
                if display_args
                else Text(
                    "(no args)",
                    style="muted",
                )
            ),
            title=title,
            title_align="left",
            subtitle=Text("running", style="muted"),
            subtitle_align="right",
            border_style=border_style,
            box=box.ROUNDED,
            padding=(1, 2),
        )
        self.console.print()
        self.console.print(panel)


    def _extract_read_file_code(self , text : str) -> tuple[int , str] | None:
        body = text
        header_match = re.match(r"Showing lines (\d+)-(\d+) of (\d+)\n\n",text)
        if header_match:
            body = text[header_match.end() :]

        code_lines : list[str] = []
        start_line : int | None = None

        for line in body.splitlines():
            m = re.match(r"^\s*(\d+)\|(.*)$",line)
            if not m:
                return None

            line_no = int(m.group(1))
            if start_line is None:
                start_line = line_no
            code_lines.append(m.group(2))
        if start_line is None:
            return None

        return start_line , "\n".join(code_lines)
        
    def _guess_language(self,path : str | None) -> str:
        if not path:
            return "text"
        suffix = Path(path).suffix.lower()
        return {
            ".py":"python",
            ".js":"javascript",
            ".jsx":"jsx",
            ".ts":"typescript",
            ".tsx":"tsx",
            ".json":"json",
            ".toml":"toml",
            ".yaml":"yaml",
            ".yml":"yml",
            ".md":"markdown",
            ".sh":"bash",
            ".zsh":"bash",
            ".rs":"rust",
            ".go":"go",
            ".java":"java",
            ".kt":"kotlin",
            ".swift":"swift",
            ".c":"c",
            ".h":"c",
            ".cpp":"cpp",
            ".hpp":"cpp",
            ".css":"css",
            ".html":"html",
            ".xml":"xml",
            ".sql":"sql",
        }.get(suffix,"text")

    def print_welcome(self, title: str, lines: list[str]) -> None:
        body = "\n".join(lines)
        self.console.print(
            Panel(
                Text(body, style="code"),
                title=Text(title, style="highlight"),
                title_align="left",
                border_style="border",
                box=box.ROUNDED,
                padding=(1, 2),
            )
        )

    def tool_call_complete(self , 
                           call_id : str ,
                            name : str ,
                            tool_kind : str | None,
                            success: bool ,
                            output : str , error : str | None,
                            metadata : dict[str,Any] | None,
                            diff : str | None,
                            truncated : bool) -> None:
        
        border_style = f"tool.{tool_kind}" if tool_kind else "tool"

        status_style = "success" if success else "error"

        title = Text.assemble(
            ("🟡","muted"),
            (name , "tool"),
            (" ","muted"),
            (f"#{call_id[:8]}","muted")
        )

        args = self._tool_args_by_call_id.get(call_id , {})
        primary_path =  None 

        blocks = []

        if isinstance(metadata, dict):
            sandbox_mode = metadata.get("sandbox_mode")
            if sandbox_mode == "docker":
                blocks.append(Text("Execution: Docker sandbox", style="muted"))
            elif sandbox_mode == "host":
                blocks.append(Text("Execution: host (not sandboxed)", style="warning"))
            if metadata.get("sandbox_fallback"):
                blocks.append(Text("Docker unavailable; host fallback used", style="warning"))
            redaction_count = metadata.get("redaction_count")
            if isinstance(redaction_count, int) and redaction_count > 0:
                blocks.append(
                    Text(f"Redacted {redaction_count} secret value(s)", style="warning")
                )

        if isinstance(metadata,dict) and isinstance(metadata.get("path"),str):
            primary_path = metadata.get("path")


        if name == "read_file" and success and primary_path:
            extracted = self._extract_read_file_code(output)
            if extracted:
                start_line, code = extracted

                shown_start = metadata.get("shown_start")
                shown_end = metadata.get("shown_end")
                total_lines = metadata.get("total_lines")
                language = self._guess_language(primary_path)

                header = display_path_rel_to_cwd(primary_path, self.cwd)
                if shown_start and shown_end and total_lines:
                    header += f" • lines {shown_start}-{shown_end} of {total_lines}"
                blocks.append(Text(header, style="muted"))
                blocks.append(
                    Syntax(
                        code,
                        language,
                        theme="monokai",
                        line_numbers=True,
                        start_line=start_line,
                        word_wrap=False,
                    )
                )

            else:
                output_display = truncate_text(
                    output,
                    self.config.model_name,
                    self._max_block_tokens,
                )
                blocks.append(
                    Syntax(
                        output_display,
                        "text",
                        theme="monokai",
                        word_wrap=False,
                    )
                )

        elif name  in {"write_file" , "edit"} and success and diff:
            output_line = output.strip() if output.strip() else "Completed"
            blocks.append(Text(output_line, style="muted"))
            diff_text = diff
            diff_display = truncate_text(
                diff_text,
                self.config.model_name,
                self._max_block_tokens,
            )
            blocks.append(
                Syntax(
                    diff_display,
                    "diff",
                    theme="monokai",
                    word_wrap=True,
                )
            )

        elif name == "shell" and success:
            command = args.get("command")

            if isinstance(command,str) and command.strip():
                blocks.append(Text(f"$ {command.strip()}", style="muted"))

            output_display = truncate_text(
                output,
                self.config.model_name,
                self._max_block_tokens
            )

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True,
                )
            )

        elif name == "list_dir" and success:
            meta = metadata or {}
            path = meta.get("path")
            summary = []

            if isinstance(path , str):
                summary.append(path)

            if summary:
                blocks.append(Text(" • ".join(summary), style="muted"))

            output_display = truncate_text(
                output,
                self.config.model_name,
                self._max_block_tokens
            )

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True
                )
            )

        elif name == "grep" and success:
            meta = metadata or {}
            matches = meta.get("matches")
            files_searched = meta.get("files_searched")

            summary= []

            if isinstance(matches , int):
                summary.append(f"{matches} matches")

            if isinstance(files_searched , int):
                summary.append(f"{files_searched} files searched")

            if summary:
                blocks.append(Text(" • ".join(summary), style="muted"))

            output_display = truncate_text(
                output , 
                self.config.model_name,
                self._max_block_tokens
            )

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True
                )
            )

        elif name == "glob" and success:
            matches = (metadata or {}).get("matches")
            summary = []

            if isinstance(matches , int):
                blocks.append(Text(f"{matches} matches" , style = "muted"))

            output_display = truncate_text(output , self.config.model_name , self._max_block_tokens)

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True
                )
            )

        elif name == "web_search" and success:
            results = (metadata or {}).get("results")
            query = args.get("query")
            summary = []

            if isinstance(query,str):
                summary.append(query)

            if isinstance(results , int):
                summary.append(f"results: {results}")

            if summary:
                blocks.append(Text(" • ".join(summary), style="muted"))

            output_display = truncate_text(
                output,
                self.config.model_name,
                self._max_block_tokens
            )

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True
                )
            )
        elif name == "web_fetch" and success:
            meta = metadata or {}
            status_code = meta.get("status_code")
            content_length = meta.get("content_length")
            url = args.get('url')
            summary = []

            if isinstance(status_code,int):
                summary.append(f"HTTP {status_code}")

            if isinstance(content_length , int):
                summary.append(f"content_length: {content_length}")

            if isinstance(url,str):
                summary.append(url)

            if summary:
                blocks.append(Text(" • ".join(summary), style="muted"))

            output_display = truncate_text(
                output,
                self.config.model_name,
                self._max_block_tokens
            )

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True
                )
            )

        elif name == "todos" and success:

            output_display = truncate_text(
                output , 
                self.config.model_name,
                self._max_block_tokens
            )
            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap=True
                )
            )

        elif name == "memory" and success:
            action = args.get("action")
            key = args.get("key")
            found = (metadata or {}).get("found")

            summary = []

            if isinstance(action,str) and action:
                summary.append(action)
            
            if isinstance(key,str) and key:
                summary.append(key)

            if isinstance(found,bool):
                summary.append("found" if found else "missing")

            if summary:
                blocks.append(Text(" • ".join(summary), style="muted"))
            
            output_display = truncate_text(
                output,
                self.config.model_name,
                self._max_block_tokens
            )

            blocks.append(
                Syntax(
                    output_display,
                    "text",
                    theme="monokai",
                    word_wrap = True
                )
            )

        else:

            if error and not success:
                blocks.append(Text(error,style='error'))
                output_display = truncate_text(output , self.config.model_name,self._max_block_tokens)

                if output_display.strip():
                    blocks.append(Syntax(
                        output_display,
                        "text",
                        theme="monokai",
                        word_wrap = True
                    ))

                else:
                    blocks.append(Text("(no output)",style="muted"))
            else:
                output_display = truncate_text(output , self.config.model_name,self._max_block_tokens)
                if output_display.strip():
                    blocks.append(Syntax(
                        output_display,
                        "text",
                        theme="monokai",
                        word_wrap=True
                    ))
                else:
                    blocks.append(Text("(no output)", style="muted"))
        
        if truncated:
            blocks.append(Text("Note: tool output was truncated", style="warning"))

        panel = Panel(
            Group(
                *blocks,
            ),
            title=title,
            title_align="left",
            subtitle=Text("done" if success else "failed", style=status_style),
            subtitle_align="right",
            border_style=border_style,
            box=box.ROUNDED,
            padding=(1,2),
        )

        self.console.print()
        self.console.print(panel)


    def handle_confirmation(self, confirmation : ToolConfirmation) -> ConfirmationResponse:
        output = [
            Text(confirmation.tool_name,style="tool"),
            Text(confirmation.description,style="code")
        ]

        if confirmation.command:
            output.append(Text(f"$ {confirmation.command}", style="warning"))

        if confirmation.diff:
            diff_text = confirmation.diff.to_diff()
            output.append(
                Syntax(
                    diff_text,
                    "diff",
                    theme="monokai",
                    word_wrap=True
                )
            )   

        self.console.print()
        self.console.print(
            Panel(
                Group(*output),
                title = Text("Approval required" , style="warning"),
                title_align="left",
                border_style="warning",
                box=box.ROUNDED,
                padding = (1,2)
            )
        )
        choice = self.console.input(
            "[warning]Approve?[/warning] [dim][y]es / [n]o / [f]eedback (or type reason):[/dim] "
        ).strip()

        lower = choice.lower()
        if lower in {"y", "yes"}:
            return ConfirmationResponse(approved=True)
        if lower in {"", "n", "no"}:
            return ConfirmationResponse(approved=False)
        if lower in {"f", "feedback"}:
            reason = self.console.input("[info]Feedback for the agent:[/info] ").strip()
            return ConfirmationResponse(approved=False, reason=reason or None)
        return ConfirmationResponse(approved=False, reason=choice)

    def show_help(self) -> None:
        self.print_slash_commands()
        self.console.print(
            Text(
                "\nTips:\n"
                "- Just type your message to chat with the agent\n"
                "- The agent can read, write, and execute code\n"
                "- Some operations require approval (can be configured)",
                style="code",
            )
        )

    def print_slash_commands(self) -> None:
        table = Table(
            title=Text("Slash Commands", style="highlight"),
            box=box.ROUNDED,
            border_style="border",
            expand=True,
            padding=(0, 1),
        )
        table.add_column("Command", style="highlight", no_wrap=True)
        table.add_column("Description", style="code")

        for command, description in SLASH_COMMANDS:
            table.add_row(command, description)

        self.console.print(table)



