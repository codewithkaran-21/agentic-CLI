import asyncio
from pathlib import Path
import sys
import click 
from agent.agent import Agent
from agent.events import AgentEventType
from agent.presistence import PresistenceManager, SessionSnapshot
from agent.session import Session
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
                f"model: {self.config.model_name}",
                f"cwd: {self.config.cwd}",
                "Type /help or /commands to see all slash commands",
            ]
        )
        self.tui.print_slash_commands()
        async with Agent(self.config, confirmation_callback = self.tui.handle_confirmation) as agent:
            self.agent = agent
            while True:
                try:
                    user_input = console.input("\n[user]>[/user] ").strip()
                    if not user_input:
                        continue

                    if user_input.startswith("/"):
                        should_continue = await self._handle_command(user_input)
                        if not should_continue:
                            break 
                        continue
                    await self._process_message(user_input)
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
                if assistant_streaming:
                    self.tui.end_assistant()
                    assistant_streaming = False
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
                
        if assistant_streaming:
            self.tui.end_assistant()
        return final_response

    async def _handle_command(self , command : str) -> bool:
        parts = command.strip().split(maxsplit=1)
        cmd_name = parts[0].lower()
        cmd_args = parts[1].strip() if len(parts) > 1 else "" 

        if cmd_name == "/exit" or cmd_name == "/quit":
            return False

        elif cmd_name in {"/help", "/commands", "/"}:
            self.tui.show_help()

        elif cmd_name == "/clear":
            self.agent.session.context_manager.clear()
            self.agent.session.loop_detector.clear()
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
                if self.agent and self.agent.session.context_manager:
                    self.agent.session.context_manager._model_name = cmd_args
                console.print(f"[success]Model changed to: {cmd_args} [/success]")
            else:
                console.print(f"Current model: {self.config.model_name}")
        elif cmd_name == "/approval":
            if cmd_args:
                try:
                    approval = ApprovalPolicy(cmd_args.lower())
                    self.config.approval = approval 
                    if self.agent:
                        self.agent.session.approval_manager.approval_policy = approval
                    console.print(
                        f"[success]Approval policy changed to: {approval.value} [/success]"
                        )
                except ValueError:
                    console.print(
                    f"[error]Incorrect approval policy: {cmd_args} [/error]"
                    )
                    console.print(
                    f"Valid options: {', '.join(p.value for p in ApprovalPolicy)}"
                    )
            else:
                console.print(f"Current approval policy: {self.config.approval.value}")
        elif cmd_name == "/stats":
            stats = self.agent.session.get_stats()
            console.print(f"\n[bold]Session Statistics [/bold]")

            for key, value in stats.items():
                console.print(f"   {key}: {value}")

        elif cmd_name == "/tools":
            tools = self.agent.session.tool_registry.get_tools()
            console.print(f"\n[bold]Available Tools ({len(tools)}) [/bold]")
            for tool in tools:
                console.print(f"  🟡  {tool.name}")
        elif cmd_name == "/mcp":
            mcp_servers = self.agent.session.mcp_manager.get_all_servers()
            console.print(f"\n[bold]MCP Servers ({len(mcp_servers)}) [/bold]")
            for server in mcp_servers:
                status = server["status"]
                status_color = "green" if status == "connected" else "red"
                console.print(f"   🟡 {server["name"]}: [{status_color}]{status}[/{status_color}] ({server["tools"]})")
        elif cmd_name == "/save":
            presistence_manager = PresistenceManager()
            sesssion_snapshot = SessionSnapshot(
                session_id = self.agent.session.session_id,
                created_at=self.agent.session.created_at,
                updated_at=self.agent.session.updated_at,
                turn_count=self.agent.session.turn_count,
                messages=self.agent.session.context_manager.get_messages(),
                total_usage=self.agent.session.context_manager.total_usage,
            )

            presistence_manager.save_session(sesssion_snapshot)
            console.print(
                f"[success]Session saved: {self.agent.session.session_id}[/success]"
            )

        elif cmd_name == "/sessions":
            presistence_manager = PresistenceManager()
            sessions = presistence_manager.list_session()
            console.print("\n[bold]Saved Sessions[/bold]")
            for s in sessions:
                console.print(f"  • {s['session_id']} (turns: {s['turn_count']}, updated: {s['updated_at']})")

        elif cmd_name == "/resume":
            if not cmd_args:
                console.print(f"[error]Usage: /resume <session_id> [/error]")
            else:
                persistence_manager = PresistenceManager()
                snapshot = persistence_manager.load_session(cmd_args)
                if not snapshot:
                    console.print(f"[error]Session does not exist [/error]")
                else:
                    session = Session(
                        config=self.config,
                    )
                    await session.initialize()
                    snapshot.messages, redaction_count = (
                        session.tool_registry.scrub_message_history(snapshot.messages)
                    )
                    session.session_id = snapshot.session_id
                    session.created_at = snapshot.created_at
                    session.updated_at = snapshot.updated_at
                    session.turn_count = snapshot.turn_count
                    session.context_manager.total_usage = snapshot.total_usage

                    for msg in snapshot.messages:
                        if msg.get("role") == "system":
                            continue
                        elif msg["role"] == "user":
                            session.context_manager.add_user_message(
                                msg.get("content", "")
                            )
                        elif msg["role"] == "assistant":
                            session.context_manager.add_assistant_message(
                                msg.get("content", ""), msg.get("tool_calls")
                            )
                        elif msg["role"] == "tool":
                            session.context_manager.add_tool_result(
                                msg.get("tool_call_id", ""), msg.get("content", "")
                            )

                    await self.agent.session.client.close()
                    await self.agent.session.mcp_manager.shutdown()

                    self.agent.session = session
                    console.print(
                        f"[success]Resumed session: {session.session_id}[/success]"
                    )
                    self.tui.print_conversation_history(
                        snapshot.messages,
                        redaction_count=redaction_count,
                    )
        elif cmd_name == "/checkpoint":
            persistence_manager = PresistenceManager()
            git_sha = await self.agent.session.checkpoint_manager.create_snapshot(
                f"checkpoint-{cmd_args or self.agent.session.turn_count}"
            )
            session_snapshot = self.agent.session.create_snapshot(git_commit_sha=git_sha)

            checkpoint_id = persistence_manager.save_checkpoint(
                session_snapshot, name=cmd_args or None
            )
            snap_note = f" (workspace snapshot: {git_sha[:8]})" if git_sha else ""
            console.print(f"[success]Checkpoint created: {checkpoint_id}{snap_note}[/success]")

        elif cmd_name == "/checkpoints":
            persistence_manager = PresistenceManager()
            checkpoints = persistence_manager.list_checkpoints()
            console.print("\n[bold]Saved Checkpoints[/bold]")
            for cp in checkpoints:
                fs_tag = " [files+chat]" if cp.get("has_file_snapshot") else " [chat only]"
                console.print(f"  • {cp['checkpoint_id']}{fs_tag} (turns: {cp['turn_count']}, updated: {cp['updated_at']})")

        elif cmd_name == "/restore":
            if not cmd_args:
                console.print(f"[error]Usage: /restore <checkpoint_id> [/error]")
            else:
                persistence_manager = PresistenceManager()
                snapshot = persistence_manager.load_checkpoint(cmd_args)
                if not snapshot:
                    console.print(f"[error]Checkpoint does not exist [/error]")
                else:
                    file_ok, file_msg = await self.agent.session.restore_snapshot(snapshot)
                    console.print(
                        f"[success]Restored checkpoint: {cmd_args} ({file_msg})[/success]"
                    )

        elif cmd_name == "/undo":
            prev_snapshot = self.agent.session.pop_undo()
            if not prev_snapshot:
                console.print("[warning]Nothing to undo.[/warning]")
            else:
                redo_sha = await self.agent.session.checkpoint_manager.create_snapshot(
                    f"redo-turn-{self.agent.session.turn_count}"
                )
                redo_snapshot = self.agent.session.create_snapshot(git_commit_sha=redo_sha)
                self.agent.session.push_redo(redo_snapshot)

                _, file_msg = await self.agent.session.restore_snapshot(prev_snapshot)
                console.print(f"[success]Undone last mutating turn ({file_msg})[/success]")

        elif cmd_name == "/redo":
            redo_snapshot = self.agent.session.pop_redo()
            if not redo_snapshot:
                console.print("[warning]Nothing to redo.[/warning]")
            else:
                undo_sha = await self.agent.session.checkpoint_manager.create_snapshot(
                    f"undo-turn-{self.agent.session.turn_count}"
                )
                undo_snapshot = self.agent.session.create_snapshot(git_commit_sha=undo_sha)
                self.agent.session._undo_stack.append(undo_snapshot)

                _, file_msg = await self.agent.session.restore_snapshot(redo_snapshot)
                console.print(f"[success]Redone turn ({file_msg})[/success]")
                    

        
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
        sys.exit(1)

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


if __name__ == "__main__":
    main()

                
