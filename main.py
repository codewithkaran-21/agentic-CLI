import asyncio
from pathlib import Path
import sys
import click 
from agent.agent import Agent
from agent.events import AgentEventType
from config.config import ApprovalPolicy, Config
from config.loader import load_config
from ui.tui import TUI, get_console


console = get_console()


class CLI:
    def __init__(self, config : Config):
        self.config = config
        self.agent : Agent | None = None
        self.config = config 
        self.tui = TUI(config,console)

    async def run_single(self , message : str) -> str | None:
        async with Agent(self.config) as agent:
            self.agent = agent 
            return await self._process_message(message)

    async def run_interactive(self) -> str | None:
        self.tui.print_welcome(
            "Karan AI Agent",
            lines=[
                f"model: nvidia/nemotron-3.5-super-vl:free",
                f"cwd: {self.config.cwd}",
                "commands /help /config /approval /model /exit",
            ]
        )
        async with Agent(self.config, confirmation_callback = self.tui.handle_confirmation) as agent:
            self.agent = agent
            while True:
                try:
                    user_input = console.input("\n[user]>[/user] ").strip()
                    if not user_input:
                        continue

                    if user_input.startswith("/"):
                        should_continue = self._handle_command(user_input)
                        if not should_continue:
                            break 
                        continue
                    return await self._process_message(user_input)
                except KeyboardInterrupt:
                    console.print("\n[dim]Use /exit to quit[/dim]")

                except EOFError:
                    break
        console.print("\n[dim]Goodbye![/dim]")
            
        
    def get_tool_kind(self,tool_name:str) -> str | None:
        if not self.agent:
            return None

        tool = self.agent.session.tool_registry.get(tool_name)
        return tool.kind.value if tool else None

    async def _process_message(self , message : str) -> str | None:
        if not self.agent:
            return None 

        assistant_streaming = False
        final_response : str | None = None
        async for event in self.agent.run(message):
            if event.type == AgentEventType.TEXT_DELTA:
                content = event.data.get("content","")
                if not assistant_streaming:
                    self.tui.begin_assistant()
                    assistant_streaming = True
                self.tui.stream_assistant_delta(content)

            elif event.type == AgentEventType.TEXT_COMPLETE:
                final_response = event.data.get("content")
                if assistant_streaming:
                    self.tui.end_assistant()
                    assistant_streaming = False

            elif event.type == AgentEventType.AGENT_ERROR:
                error = event.data.get("error","Unknown error")
                console.print(f"\n[error]Error: {error}[/error]")

            elif event.type == AgentEventType.TOOL_CALL_START:
                tool_name = event.data.get("name","Unknown")

                tool_kind = self.get_tool_kind(tool_name)
                self.tui.tool_call_start(
                    event.data.get("call_id",""),
                    tool_name,
                    tool_kind,
                    event.data.get("arguments",{})

                )
            elif event.type == AgentEventType.TOOL_CALL_FINISH:
                tool_name = event.data.get("name","unknown")
                tool_kind = self.get_tool_kind(tool_name)
                self.tui.tool_call_complete(
                    event.data.get("call_id",""),
                    tool_name,
                    tool_kind,
                    event.data.get("success",False),
                    event.data.get("output",""),
                    event.data.get("error"),
                    event.data.get("metadata"),
                    event.data.get("diff"),
                    event.data.get("truncated",False)
                    
                )
                
        return final_response

    def _handle_command(self , command : str) -> bool:
        cmd = command.strip().lower()
        parts = cmd.split(maxsplit=1)
        cmd_name = parts[0]
        cmd_args = parts[1] if len(parts) > 1 else "" 

        if cmd_name == "/exit" or cmd_name == "/quit":
            return False

        elif cmd_name == "/help":
            self.tui.show_help()

        elif cmd_name == "/clear":
            self.agent.session.context_manager.clear()
            self.agent.session.session_loop_detector.clear()
            console.print("[success]Conversation cleared [/success]")

        elif cmd_name == "/config":
            console.print("\n[bold]Current Configuration[/bold]")
            console.print(f"  Model: {self.config.model_name}")
            console.print(f"  Temperature: {self.config.temperature}")
            console.print(f"  Approval: {self.config.approval.value}")
            console.print(f"  Working Dir: {self.config.cwd}")
            console.print(f"  Max Turns: {self.config.max_turns}")
            console.print(f"  Hooks Enabled: {self.config.hooks_enabled}")

        elif cmd_name == "/model":
            if cmd_args:
                self.config.model_name = cmd_args
                console.print(f"[success]Model changed to: {cmd_args} [/success]")
            else:
                console.print(f"Current model: {self.config.model_name}")
        elif cmd_name == "/approval":
            if cmd_args:
                try:
                    approval = ApprovalPolicy(cmd_args)
                    self.config.approval = approval 
                    console.print(
                        f"[success]Approval policy changed to: {cmd_args} [/success]"
                        )
                except:
                    console.print(
                    f"[error]Incorrect approval policy: {cmd_args} [/error]"
                    )
                    console.print(
                    f"Valid options: {', '.join(p for p in ApprovalPolicy)}"
                    )
            else:
                console.print(f"Current approval policy: {self.config.approval.value}")
        elif cmd_name == "/stats":
            stats = self.agent.session.get_stats()
            console.print(f"\n[bold]Session Statistics [/bold]")

            for key, value in stats.items():
                console.print(f"   {key}: {value}")

        elif cmd_name == "/tools":
            tools = self.agent.session.tool_registry()
            console.print(f"\n[bold]Availabile Tools ({len(tools)}) [/bold]")
            for tool in tools:
                console.print(f"  🟡  {tool.name}")
        elif cmd_name == "/mcp":
            mcp_servers = self.agent.session.mcp_manager.get_all_servers()
            for name, client in self._clients.items():
                sever_info = {
                    "name" : name ,
                    "status" : client.status 
                }
        else:
            console.print(f"[error]Unknown command: {cmd_name} [/error]")

        return True 

@click.command
@click.argument("prompt",required=False)
@click.option(
    "--cwd",
    "-c",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Current working directory",
)
def main(prompt : str | None,
         cwd : Path | None):
    try:
        config = load_config(cwd=cwd)
    except Exception as e:
        console.print(f"[error]Configuration Error: {e}[/error]")

    errors = config.validate()

    if errors:
        for error in errors:
            console.print(f"[error]{error}[/error]")

        sys.exit(1)

    cli = CLI(config)

    # messages = [{"role": "user", "content": prompt}]
    if prompt:
        result = asyncio.run(cli.run_single(prompt))
        if result is None:
            sys.exit(1)
        else:
            asyncio.run(cli.run_interactive())
main()

                
