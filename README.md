# agentic-CLI

A terminal-first, autonomous AI coding agent built in Python for exploring, editing, testing, and debugging local repositories inside a multi-layered safety and execution environment.

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/LLM-OpenAI%20%2F%20OpenRouter-4B5DFF" alt="OpenAI Compatible" />
  <img src="https://img.shields.io/badge/Tests-44%20Passed-2EA44F" alt="44 Tests Passed" />
  <img src="https://img.shields.io/badge/Live%20Eval-8%2F10%20(8%2F8%20Executed)-0E8A16" alt="Live Eval" />
  <img src="https://img.shields.io/badge/License-MIT-blue" alt="License" />
</p>

---

## Table of Contents

1. [Overview](#overview)
2. [High-Level Architecture](#high-level-architecture)
3. [Detailed Component Breakdown](#detailed-component-breakdown)
   - [1. CLI &amp; Interactive Runtime (`main.py`)](#1-cli--interactive-runtime-mainpy)
   - [2. Agent Loop, Session &amp; Events (`agent/`)](#2-agent-loop-session--events-agent)
   - [3. Streaming LLM Client (`client/`)](#3-streaming-llm-client-client)
   - [4. Context Engineering, AST Repo Map, Compaction &amp; Loop Detection (`context/`, `prompts/`)](#4-context-engineering-ast-repo-map-compaction--loop-detection-context-prompts)
   - [5. Tool System, Built-In Tools &amp; Post-Edit Diagnostics (`tool/`)](#5-tool-system-built-in-tools--post-edit-diagnostics-tool)
   - [6. Subagents, Plugin Discovery &amp; MCP Integration (`tool/subagents.py`, `tool/discovery.py`, `tool/mcp/`)](#6-subagents-plugin-discovery--mcp-integration-toolsubagentspy-tooldiscoverypy-toolmcp)
   - [7. Atomic Git-Backed Checkpoints &amp; Session Persistence (`agent/checkpoints.py`, `agent/presistence.py`)](#7-atomic-git-backed-checkpoints--session-persistence-agentcheckpointspy-agentpresistencepy)
   - [8. Multi-Layered Security, Docker Sandboxing &amp; Secret Redaction (`saftey/`, `utils/paths.py`, `tool/builtin/shell.py`)](#8-multi-layered-security-docker-sandboxing--secret-redaction-saftey-utilspathspy-toolbuiltinshellpy)
   - [9. Lifecycle Hooks (`hooks/`)](#9-lifecycle-hooks-hooks)
   - [10. Rich Terminal UI (`ui/tui.py`)](#10-rich-terminal-ui-uituipy)
   - [11. Configuration System (`config/`)](#11-configuration-system-config)
4. [Project Structure](#project-structure)
5. [Getting Started](#getting-started)
6. [Interactive Slash Commands](#interactive-slash-commands)
7. [Testing &amp; Automated Evaluation Results](#testing--evaluation-results)
8. [Further Documentation &amp; License](#further-documentation--license)

---

## Overview

**agentic-CLI** is designed as a modular coding-agent runtime rather than a simple chat wrapper. Every user request runs through an event-driven, streaming tool-use loop grounded in repository structure, workspace boundaries, and deterministic verification:

- **Repository-aware context:** Generates a multi-language AST & Tree-sitter repository map (Python, JS/TS/TSX, Go, Rust) ranked by cross-module import references and injects it alongside project rules (`AGENT.MD`) and user memory.
- **Closed-loop self-healing:** Runs automatic post-edit syntax diagnostics (`compile()` for Python; Tree-sitter AST error checks + `node --check` / `gofmt -e` for JS/TS/Go/Rust) after every `write_file` and `edit` call, and detects repetitive tool-call loops before the model gets stuck.
- **Reversible execution:** Automatically snapshots workspace files in an isolated shadow bare-Git repository before mutating turns so `/undo`, `/redo`, `/checkpoint`, and `/restore` roll back both disk state and conversation memory atomically.
- **Defense-in-depth security:** Combines 6 approval policies, interactive human-in-the-loop rejection feedback, strict workspace path jailing, protected-file rules (`.env`, keys, credentials), optional Docker container isolation (`--network none`, CPU/RAM/PID limits, protected-file masking), and central secret scrubbing across all tool outputs.
- **Reproducible evaluation:** Ships with a **44-test `pytest` suite** and an isolated **10-task coding benchmark** (`evals/`) measuring Pass@1, turns, token usage, KV-cache hit rate, latency, and tool error rate.

---

## High-Level Architecture

```mermaid
flowchart TD
    User[User] --> CLI[main.py CLI]
    CLI --> Loader[config/loader.py]
    Loader --> Config[config/config.py]

    CLI --> Agent[agent/agent.py]
    Agent --> Session[agent/session.py]
    Session --> Context[context/manager.py + repo_map.py]
    Session --> Compactor[context/compaction.py]
    Session --> LoopDet[context/loop_detector.py]
    Session --> Checkpoints[agent/checkpoints.py + presistence.py]
    Session --> Registry[tool/register.py]
    Session --> LLM[client/llm_client.py]

    LLM --> Provider[OpenAI / OpenRouter API]
    Registry --> Approval[saftey/approval.py]
    Registry --> Redactor[saftey/redactor.py]
    Registry --> Builtins[tool/builtin/* + diagnostics.py]
    Registry --> Subagents[tool/subagents.py]
    Registry --> MCP[tool/mcp/*]
    Registry --> Discovery[tool/discovery.py]

    Agent --> Hooks[hooks/hooks_system.py]
    Agent --> TUI[ui/tui.py]
```

### Turn Execution Sequence

```mermaid
sequenceDiagram
    participant U as User
    participant A as Agent Loop
    participant SG as ShadowGitManager
    participant L as LLMClient
    participant R as ToolRegistry + Safety
    participant C as ContextManager

    U->>A: Send prompt
    A->>A: Capture pre-run SessionSnapshot
    A->>C: Add user message & check compression threshold (80%)
    A->>L: chat_completion(messages, tool_schemas, stream=True)
    L-->>A: Text deltas + Tool calls + TokenUsage
    alt First mutating tool in prompt
        A->>SG: create_snapshot() -> git_commit_sha
        A->>A: Push pre-run snapshot onto undo stack (if not rejected)
    end
    A->>R: invoke(tool_name, params)
    R->>R: Validate params -> Approval check -> Execute -> Diagnostics -> SecretRedactor
    R-->>A: Scrubbed ToolResult
    A->>C: Append tool result, record LoopDetector, update usage & prune old outputs
    A-->>U: Stream final answer (or /undo to revert disk + chat)
```

---

## Detailed Component Breakdown

### 1. CLI & Interactive Runtime (`main.py`)

- Built with `click`, exposing two execution modes:
  - **Single-prompt mode:** `python main.py "prompt"` runs `CLI.run_single()` and exits non-zero if no response is returned.
  - **Interactive REPL mode:** `python main.py` prints a welcome panel and slash-command table, then runs `CLI.run_interactive()` inside an `async with Agent(...)` context manager so HTTP clients and MCP servers shut down cleanly on exit.
- Supports `--cwd` / `-c` to target any local directory.
- Dispatches all `/` commands via `CLI._handle_command()` while preserving argument casing (important for model names, session IDs, and checkpoint names).

---

### 2. Agent Loop, Session & Events (`agent/`)

- **Agent Loop ([`agent/agent.py`](agent/agent.py)):**
  - `Agent.run(message)` initializes the `Session` if needed, captures a deep-copied pre-run `SessionSnapshot`, fires `before_agent` hooks, appends the user message, runs `_agentic_loop()` up to `config.max_turns`, fires `after_agent` hooks, and yields typed `AgentEvent` objects (`AGENT_START`, `TEXT_DELTA`, `TEXT_COMPLETE`, `TOOL_CALL_START`, `TOOL_CALL_FINISH`, `AGENT_ERROR`, `AGENT_END`).
  - Before the **first mutating tool** in a run executes, `Agent` triggers a lazy shadow-Git snapshot (`ShadowGitManager.create_snapshot()`). If the tool is not rejected by policy or user confirmation, the snapshot is pushed onto `Session._undo_stack`. Read-only prompts incur zero snapshot overhead.
  - Serializes tool calls as valid JSON strings in assistant message history and tracks `TokenUsage` from `StreamEventType.MESSAGE_COMPLETE`.
- **Session State ([`agent/session.py`](agent/session.py)):**
  - Owns the `LLMClient`, `ToolRegistry`, `ToolDiscoveryManager`, `MCPManager`, `ChatCompactor`, `ApprovalManager`, `LoopDetector`, `HookSystem`, `ShadowGitManager`, `ContextManager`, and `_undo_stack` / `_redo_stack`.
  - Loads persistent user notes from `<data_dir>/user_memory.json` on `initialize()` and injects them into the system prompt.
  - Exposes `create_snapshot()`, `restore_snapshot()` (restoring both disk files and message history), and `get_stats()`.
- **Typed Events ([`agent/events.py`](agent/events.py)):**
  - Defines `AgentEventType` and factory methods on `AgentEvent` so the CLI/TUI stays decoupled from internal loop execution.

---

### 3. Streaming LLM Client (`client/`)

- **Client ([`client/llm_client.py`](client/llm_client.py)):**
  - Wraps `AsyncOpenAI` using `config.api_key`, `config.base_url`, `config.model_name`, and `config.temperature`.
  - Converts tool definitions to OpenAI function-calling schemas (`tool_choice = "auto"`).
  - Supports both streaming (`_stream_response`) and non-streaming (`_non_stream_response`, used by `ChatCompactor`) completions.
  - Implements exponential backoff retries (`2**attempt` seconds, up to `_max_retries = 3`) on `RateLimitError` and `APIConnectionError`, yielding `StreamEventType.ERROR` on exhaustion or `APIError`.
- **Response Models ([`client/response.py`](client/response.py)):**
  - Defines `TextDelta`, `ToolCallDelta`, `ToolCall`, `TokenUsage` (tracking `prompt_tokens`, `completion_tokens`, `total_tokens`, and `cached_tokens` with `__add__`), `StreamEvent`, `ToolResultMessage`, and `parse_tool_call_arguments()` (safely guaranteeing a `dict` even if model JSON is malformed).

---

### 4. Context Engineering, AST Repo Map, Compaction & Loop Detection (`context/`, `prompts/`)

- **System Prompt Builder ([`prompts/system.py`](prompts/system.py)):**
  - Assembles modular prompt sections: Identity, `AGENTS.md` specification, live Environment (date, OS, working directory, platform shell), AST Repository Map, Security Guidelines, Operational/Coding Guidelines, Project Instructions (`AGENT.MD`), User Instructions, Remembered Context (`user_memory.json`), and dynamic Tool/Subagent Guidelines.
- **AST / Tree-sitter Repository Map ([`context/repo_map.py`](context/repo_map.py)):**
  - `RepoMapGenerator` walks source files across **Python** (`.py`), **JavaScript** (`.js`, `.jsx`, `.mjs`, `.cjs`), **TypeScript** (`.ts`, `.mts`, `.cts`, `.tsx`), **Go** (`.go`), and **Rust** (`.rs`), skipping `.git`, `.venv`, `node_modules`, `__pycache__`, caches, `build`, `dist`, `target`, and protected paths (capped at `5,000` files / `1 MB` per file / `50 MB` total).
  - Uses Python's stdlib `ast` module for `.py` and compiled **Tree-sitter** parsers (`tree-sitter`, `tree-sitter-javascript`, `tree-sitter-typescript`, `tree-sitter-go`, `tree-sitter-rust`) for JS/TS/Go/Rust to extract imports, functions/methods, classes, interfaces, type aliases, enums, structs, traits, and `impl` blocks.
  - Ranks modules by incoming local import reference count (`reference_count`) and greedily packs the highest-impact modules within `config.repo_map_token_budget` (default `1,800` tokens, counted via `tiktoken`).
- **Context Manager ([`context/manager.py`](context/manager.py)):**
  - Maintains `MessageItem` history with per-message token counts via [`utils/text.py`](utils/text.py) (`tiktoken` encoding for model with `cl100k_base` fallback).
  - **Automatic Compression Check:** `needs_compression()` returns `True` when latest usage reaches `80%` of `config.context_window` (`256,000` default).
  - **Tool Output Pruning:** `prune_tool_output()` protects the most recent `40,000` tokens (`PRUNE_PROTECT_TOKENS`) and, once older tool outputs exceed `20,000` tokens (`PRUNE_MINIMUM_TOKENS`), replaces only older `"tool"` message contents with `"[Old tool result content cleared]"` while leaving user and assistant messages intact.
- **Conversation Compaction ([`context/compaction.py`](context/compaction.py)):**
  - `ChatCompactor` formats prior user, assistant, tool-call, and tool-result turns (truncating oversized payloads) and asks the LLM to produce a structured continuation prompt (`ORIGINAL GOAL`, `COMPLETED ACTIONS`, `CURRENT STATE`, `IN-PROGRESS WORK`, `REMAINING TASKS`, `NEXT STEP`, `KEY CONTEXT`), which `ContextManager.replace_with_summary()` installs as the compacted baseline.
- **Loop Detector ([`context/loop_detector.py`](context/loop_detector.py)):**
  - Tracks a rolling `deque(maxlen=20)` of action signatures (`tool_call|<name>|<sorted_args>` and `response|<text>`).
  - Triggers a loop-breaker system notice if the exact same action repeats `3` times (`max_exact_repeats`) or a repeating cycle of length `2..3` (`max_cycle_length`) appears back-to-back.

---

### 5. Tool System, Built-In Tools & Post-Edit Diagnostics (`tool/`)

All tools inherit from `Tool` in [`tool/base.py`](tool/base.py), declare a Pydantic `BaseModel` schema for OpenAI JSON schema generation + parameter validation, specify a `ToolKind` (`read`, `write`, `shell`, `network`, `memory`, `mcp`), and optionally provide a `ToolConfirmation` (with `FileDiff`, `affected_paths`, `command`, and `is_dangerous`).

| Tool           | Kind        | Capabilities & Safeguards                                                                                                                                                                                                                                                        |
| :------------- | :---------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `read_file`  | `read`    | Reads UTF-8/Latin-1 text files with 1-based `offset` and `limit`, formats with line numbers, enforces `10 MB` max file size and `50,000` token output truncation, rejects binary files (`\x00` byte check), and respects path jail / protected paths.                  |
| `write_file` | `write`   | Creates or overwrites files (optional `create_directories`), generates unified `FileDiff`, flags overwrites as `is_dangerous=True` for confirmation, enforces path jail / protected paths, and appends multi-language syntax diagnostics. |
| `edit`       | `write`   | Performs exact string replacement (`old_string` -> `new_string`), supports new-file creation when `old_string == ""`, rejects ambiguous multi-matches unless `replace_all=True`, provides helpful near-match line hints on miss, and appends multi-language syntax diagnostics. |
| `list_dir`   | `read`    | Lists directory contents sorted directories-first, supports `include_hidden`, and hides protected paths (such as `.env`, `.ssh`, `*.key`) even when `include_hidden=True`.                                                                                             |
| `glob`       | `read`    | Recursively matches glob patterns (`**`), excludes protected files from results, and caps output at 1,000 matches.                                                                                                                                                             |
| `grep`       | `read`    | Regex content search with `case_insensitive` support, automatically skips `node_modules`, `__pycache__`, `.git`, `.venv`, binary files, and protected paths, and groups matches by relative file path with line numbers.                                               |
| `shell`      | `shell`   | Runs commands via `cmd.exe`/`/bin/bash` (`host` mode) or isolated `docker run` (`docker` mode) with configurable timeout (`1..600s`, default `120s`), blocked-command checks, env sanitization, and `100 KB` output cap.                                         |
| `todos`      | `memory`  | Session task tracker supporting `add`, `complete`, `list`, and `clear` actions with short 8-char UUIDs.                                                                                                                                                                  |
| `memory`     | `memory`  | Persistent key-value user memory (`set`, `get`, `delete`, `list`, `clear`) stored in `<data_dir>/user_memory.json` and automatically injected into future sessions.                                                                                                  |
| `web_search` | `network` | Asynchronous DuckDuckGo web search (`ddgs` via `asyncio.to_thread`) returning titles, URLs, and snippets (`max_results` `1..20`).                                                                                                                                        |
| `web_fetch`  | `network` | Async HTTP/HTTPS GET fetcher via `httpx` with redirect following, timeout (`5..120s`), status/content-length metadata, and `100 KB` cap.                                                                                                                                   |

- **Post-Edit Diagnostics ([`tool/diagnostics.py`](tool/diagnostics.py)):**
  - Automatically runs syntax validation immediately after `write_file` and `edit`:
    - **Python (`.py`, `.pyi`):** In-process `compile(source, path, "exec")` check.
    - **JS / TS / TSX / Go / Rust:** In-process **Tree-sitter** AST error/missing-node detection reporting up to 5 `<file>:<line>` diagnostics (even without external compilers installed), plus `node --check` for JS and `gofmt -e` for Go when available on `PATH`.
  - Any diagnostics are appended directly to `ToolResult.output` (`[Diagnostics]`) and `metadata["diagnostics"]` so the agent fixes syntax errors on the next turn.

---

### 6. Subagents, Plugin Discovery & MCP Integration (`tool/subagents.py`, `tool/discovery.py`, `tool/mcp/`)

- **Built-In Subagents ([`tool/subagents.py`](tool/subagents.py)):**
  - `subagent_codebase_investigator`: Read-only explorer restricted to `["read_file", "grep", "glob", "list_dir"]` (`max_turns=20`, `timeout=600s`).
  - `subagent_code_reviewer`: Read-only reviewer restricted to `["read_file", "grep", "list_dir"]` (`max_turns=10`, `timeout=300s`).
  - Each subagent spawns an isolated `Agent` instance with a scoped `Config` derived from `config.to_dict()`.
- **Custom Tool Discovery ([`tool/discovery.py`](tool/discovery.py)):**
  - `ToolDiscoveryManager` scans `<cwd>/.ai-agent/tools/*.py` and `<config_dir>/.ai-agent/tools/*.py`, dynamically loads concrete `Tool` subclasses, and registers them into `ToolRegistry` (see [`.ai-agent/tools/test_tool.py`](.ai-agent/tools/test_tool.py)).
- **MCP Support ([`tool/mcp/`](tool/mcp/)):**
  - `MCPManager` initializes configured `stdio` (`StdioTransport`) and `http/sse` (`SSETransport`) MCP servers concurrently with per-server `startup_timeout_sec` using `fastmcp.Client`.
  - Wraps remote MCP tools as `<server_name>__<tool_name>` `MCPTool` instances (`ToolKind.MCP`) so they integrate seamlessly with schema export, approval checks, and secret redaction.

---

### 7. Atomic Git-Backed Checkpoints & Session Persistence (`agent/checkpoints.py`, `agent/presistence.py`)

- **Shadow Git Snapshot Engine ([`agent/checkpoints.py`](agent/checkpoints.py)):**
  - `ShadowGitManager` initializes an isolated bare Git repository per workspace under `<data_dir>/shadow_git/<sha256(cwd)[:16]>` using `GIT_DIR`, `GIT_WORK_TREE`, and `GIT_INDEX_FILE`.
  - Syncs workspace `.gitignore` plus `DEFAULT_EXCLUDES` (`.git/`, `.venv/`, `venv/`, `node_modules/`, `__pycache__/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `dist/`, `build/`, `.env`, `.env.*`) into `<git_dir>/info/exclude` so sensitive files and dependencies are never overwritten or deleted.
  - **Snapshot (`create_snapshot`):** Runs `git add -A` -> `git write-tree` -> `git commit-tree` (preserving parent lineage without touching the user's `.git` history or branches). Works even in directories without `.git`.
  - **Restore (`restore_snapshot`):** Validates the commit SHA, runs `git read-tree --reset -u <sha>` to restore tracked files, and runs `git clean -fd` to remove non-ignored files created after the snapshot.
- **Session & Checkpoint Persistence ([`agent/presistence.py`](agent/presistence.py)):**
  - `PresistenceManager` stores sessions in `<data_dir>/sessions/<session_id>.json` (`0700` dirs, `0600` files) and checkpoints in `<data_dir>/checkpoints/<id>.json`.
  - `SessionSnapshot` persists `session_id`, ISO timestamps, `turn_count`, `messages`, `TokenUsage`, and `git_commit_sha`.
  - Before saving, `main.py` scrubs saved assistant and tool messages through `SecretRedactor` so secrets are never written to disk snapshots.

---

### 8. Multi-Layered Security, Docker Sandboxing & Secret Redaction (`saftey/`, `utils/paths.py`, `tool/builtin/shell.py`)

1. **Approval Policies & Feedback Steering ([`saftey/approval.py`](saftey/approval.py)):**

   - **6 Policy Modes:**
     - `on-request` (default): Auto-approves read-only tools, safe read-only shell commands (`ls`, `git status`, `grep`, etc.), and non-dangerous edits inside `cwd`; prompts on other shell commands, outside-workspace paths, and dangerous operations (like file overwrites).
     - `on-failure` / `auto`: Auto-approves non-blocked commands and workspace operations.
     - `auto-edit`: Auto-approves edits inside `cwd` and safe commands; prompts on other shell commands and dangerous ops.
     - `never`: Auto-approves safe operations and silently rejects anything requiring confirmation or outside `cwd`.
     - `yolo`: Auto-approves all operations.
   - **Rejection with Feedback:** `ConfirmationResponse(approved, reason)` lets the user reply `[f]` (or type instructions directly) when denying a tool call; `ToolRegistry.invoke()` passes `User rejected the operation. Feedback: <reason>` back to the LLM as the tool result so the model corrects course immediately.
2. **Workspace Path Jail & Protected Paths ([`utils/paths.py`](utils/paths.py)):**

   - `resolve_workspace_path()` resolves symlinks and `..` segments, raising `WorkspaceEscapeError` if a path leaves `cwd` (unless `security.allow_outside_workspace = true`).
   - `is_protected_path()` raises `ProtectedPathError` on `.env`, `.env.*`, `.ssh`, `.aws`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`, `credentials`, and `credentials.*` (unless `security.allow_protected_paths = true`).
3. **Shell Environment Filtering & Docker Container Sandbox ([`tool/builtin/shell.py`](tool/builtin/shell.py)):**

   - **Host Environment Sanitization:** Strips env vars matching `*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, `*PASSWD*`, and `*CREDENTIAL*` before launching subprocesses.
   - **Docker Sandbox (`sandbox.mode = "docker"`):**
     - Verifies Docker daemon availability (`docker info`); fails closed by default unless `sandbox.fallback_to_host = true`.
     - Runs commands via `docker run --rm --init --pull=never --name agentic-sandbox-<uuid>` with:
       - `--network none` (or `bridge` if `network_enabled = true`)
       - `--memory <limit> --memory-swap <limit> --cpus <n> --pids-limit <n>`
       - `--cap-drop ALL --security-opt no-new-privileges`
       - Workspace bind-mounted at `/workspace`, plus empty read-only bind-mounts masking every protected file/directory (e.g., `.env`, `.ssh`) inside the container
     - On timeout or cancellation, forcefully removes the named container via `docker rm -f` so no orphaned containers remain.
4. **Central Output Secret Redaction ([`saftey/redactor.py`](saftey/redactor.py), [`tool/register.py`](tool/register.py)):**

   - `ToolRegistry.invoke()` runs `SecretRedactor.scrub_result()` on every `ToolResult` (covering `output`, `error`, `metadata`, and `FileDiff` `old_content`/`new_content`/`path`) **before** firing `after_tool` hooks or returning to `Agent`/`TUI`.
   - Scrubs both **runtime environment secret literals** (env vars matching `KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL` with length $\ge 8$ -> `[REDACTED:<VAR_NAME>]`) and **8 credential regex detectors**:
     - GitHub PATs (`github_pat_...`, `gh[pousr]_...`)
     - OpenAI / OpenRouter keys (`sk-...`, `sk-or-v1-...`)
     - AWS access keys (`AKIA...`)
     - `Bearer ...` tokens & 3-segment JWTs
     - Connection-string passwords (`scheme://user:pass@host`)
     - PEM private key blocks (`-----BEGIN ... PRIVATE KEY-----`)

---

### 9. Lifecycle Hooks (`hooks/`)

- [`hooks/hooks_system.py`](hooks/hooks_system.py) executes user-configured shell commands or inline scripts asynchronously at 5 lifecycle triggers: `before_agent`, `after_agent`, `before_tool`, `after_tool`, and `on_error`.
- Injects contextual environment variables into each hook process (`AI_AGENT_TRIGGER`, `AI_AGENT_CWD`, `AI_AGENT_USER_MESSAGE`, `AI_AGENT_RESPONSE`, `AI_AGENT_TOOL_NAME`, `AI_AGENT_TOOL_PARAMS`, `AI_AGENT_TOOL_RESULT`, `AI_AGENT_ERROR`) and enforces `timeout_sec` with process-group cleanup.

---

### 10. Rich Terminal UI (`ui/tui.py`)

- Built with `rich`, featuring a custom `AGENT_THEME` color scheme by tool kind (`read`, `write`, `shell`, `network`, `memory`, `mcp`).
- Streams assistant responses in real time, displays tool-call start/completion panels with formatted arguments, renders language-detected syntax blocks for `read_file` and unified `diff` blocks for `write_file`/`edit`, displays sandbox/redaction indicators when active, renders restored conversation history on `/resume`, and provides interactive `[y]es / [n]o / [f]eedback` approval panels.

---

### 11. Configuration System (`config/`)

- [`config/loader.py`](config/loader.py) loads configuration in layered precedence:
  1. `.env` via `python-dotenv` (`API_KEY`, `BASE_URL`)
  2. System-level TOML at `<user_config_dir("ai-agent")>/config.toml`
  3. Project-level TOML at `<cwd>/.ai-agent/config.toml` (deep-merged over system config)
  4. Project `AGENT.MD` at `<cwd>/AGENT.MD` (loaded into `devloper_instructions` if unset)
- Validated by Pydantic models in [`config/config.py`](config/config.py): `ModelConfig`, `ShellEnvironmentPolicy`, `SandboxConfig`, `SecurityConfig`, `MCPServerConfig`, `HookConfig`, and `Config`.

---

## Project Structure

```text
agentic-ide/
├── main.py                        # Click CLI entry point & interactive slash-command loop
├── pytest.ini                     # Pytest & pytest-asyncio configuration
├── README.md                      # Detailed project documentation & benchmark results
├── ROADMAP.md                     # Feature architecture & implementation roadmap
├── EVALUATION_AND_RESUME_GUIDE.md # Benchmark metric definitions & resume guide
├── .ai-agent/
│   ├── config.toml                # Project-level config (model, hooks, MCP servers)
│   └── tools/test_tool.py         # Example dynamically discovered custom tool
├── agent/
│   ├── agent.py                   # Core streaming agent loop & pre-mutation snapshot trigger
│   ├── checkpoints.py             # ShadowGitManager (isolated bare-Git workspace snapshots)
│   ├── events.py                  # Typed AgentEvent stream events
│   ├── presistence.py             # SessionSnapshot & PresistenceManager (sessions/checkpoints)
│   └── session.py                 # Session lifecycle, undo/redo stacks, memory loading
├── client/
│   ├── llm_client.py              # AsyncOpenAI streaming/non-streaming client with retries
│   └── response.py                # StreamEvent, TokenUsage, ToolCall, ToolResultMessage
├── config/
│   ├── config.py                  # Pydantic Config, ModelConfig, SandboxConfig, SecurityConfig
│   └── loader.py                  # .env + system/project TOML + AGENT.MD loader
├── context/
│   ├── compaction.py              # Conversation history summarization (ChatCompactor)
│   ├── loop_detector.py           # Exact-repeat & cycle detection
│   ├── manager.py                 # ContextManager, repo map injection, token pruning
│   └── repo_map.py                # AST + Tree-sitter repo map (Python, JS/TS, Go, Rust)
├── evals/
│   ├── README.md                  # Benchmark runner usage guide
│   ├── runner.py                  # Automated coding eval harness (--mode mock | live)
│   ├── schema.py                  # EvalTask, EvalTaskResult, EvalSuiteReport dataclasses
│   └── tasks.json                 # 10 isolated coding tasks across 5 categories
├── hooks/
│   └── hooks_system.py            # Async lifecycle hook executor
├── prompts/
│   └── system.py                  # System prompt builder (identity, security, repo map, tools)
├── saftey/
│   ├── approval.py                # Policy-based command/path approval + feedback support
│   └── redactor.py                # SecretRedactor (env literals & credential regex scrubbing)
├── scripts/
│   └── test_tool.py               # Example hook logging script
├── tests/                         # 44-test pytest unit & integration suite
├── tool/
│   ├── base.py                    # Tool ABC, ToolResult, FileDiff, ConfirmationResponse
│   ├── diagnostics.py             # Post-edit syntax diagnostics (Python, JS/TS, Go, Rust)
│   ├── discovery.py               # Dynamic .ai-agent/tools/*.py loader
│   ├── register.py                # ToolRegistry (validation, approval, execution, redaction)
│   ├── subagents.py               # codebase_investigator & code_reviewer subagents
│   ├── builtin/                   # read_file, write_file, edit_file, list_dir, glob, grep,
│   │                              # shell, todo, memory, web_search, web_fetch
│   └── mcp/                       # FastMCP client, manager, and tool wrapper
├── ui/
│   └── tui.py                     # Rich terminal UI, diff rendering, interactive confirmation
└── utils/
    ├── errors.py                  # AgentError & ConfigError
    ├── paths.py                   # Workspace path jail, protected patterns, binary detection
    └── text.py                    # tiktoken counting & line/char truncation
```

---

## Getting Started

### 1. Create and Activate a Virtual Environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

*(On Linux/macOS: `source .venv/bin/activate`)*

### 2. Install Dependencies

```bash
pip install openai rich pydantic click platformdirs tomli python-dotenv tiktoken httpx ddgs fastmcp tree-sitter tree-sitter-javascript tree-sitter-typescript tree-sitter-go tree-sitter-rust pytest pytest-asyncio
```

### 3. Configure `.env`

```env
API_KEY=your-api-key
BASE_URL=https://openrouter.ai/api/v1
```

### 4. Optional `.ai-agent/config.toml`

```toml
hooks_enabled = true
approval_policy = "on-request"
repo_map_token_budget = 1800
max_turns = 100
max_tool_output_tokens = 50000

[model]
name = "nvidia/nemotron-3.5-super-vl:free"
temperature = 0.0
context_window = 256000

[sandbox]
mode = "host"              # "host" or "docker"
image = "python:3.12-slim"
network_enabled = false
memory_limit = "512m"
cpus = 1.0
pids_limit = 64
fallback_to_host = false

[security]
allow_outside_workspace = false
allow_protected_paths = false
redact_sensitive_environment = true
redact_min_length = 8
```

### 5. Run the CLI

```bash
# Interactive mode
python main.py

# Single-prompt mode
python main.py "Explain the repository architecture and run the tests"

# Target a specific workspace directory
python main.py --cwd /path/to/project
```

---

## Interactive Slash Commands

| Command                      | Description                                                                                           |
| :--------------------------- | :---------------------------------------------------------------------------------------------------- |
| `/help`, `/commands`     | Show all available slash commands                                                                     |
| `/config`                  | Display active model, temperature, approval mode, and working directory                               |
| `/model <name>`            | Switch the active model for the session                                                               |
| `/approval <mode>`         | Switch approval policy (`on-request`, `on-failure`, `auto`, `auto-edit`, `never`, `yolo`) |
| `/stats`                   | Show session turns, message count, token usage, tools, and MCP servers                                |
| `/tools`                   | List all registered built-in, discovered, subagent, and MCP tools                                     |
| `/mcp`                     | Show connected MCP server status and tool counts                                                      |
| `/save`                    | Save current conversation session to disk                                                             |
| `/sessions`                | List saved sessions                                                                                   |
| `/resume <session_id>`     | Resume a previously saved session and render conversation history                                     |
| `/checkpoint [name]`       | Create an atomic workspace (shadow Git) + conversation checkpoint                                     |
| `/checkpoints`             | List saved checkpoints and whether they include a file snapshot                                       |
| `/restore <checkpoint_id>` | Restore both workspace files and conversation from a checkpoint                                       |
| `/undo`                    | Revert the last mutating turn (both files on disk and chat history)                                   |
| `/redo`                    | Reapply the last undone turn                                                                          |
| `/clear`                   | Clear conversation history and loop-detector state                                                    |
| `/exit`, `/quit`         | Exit the agent                                                                                        |

---

## Testing & Automated Evaluation Results

### Unit & Integration Test Suite (`pytest`)

Run the full test suite covering tools, approval policies, path jailing, protected paths, secret redaction, Docker sandbox flags/timeouts, AST repo map, post-edit diagnostics, shadow-Git checkpoints, agent loop, and eval runner:

```bash
python -m pytest -v
```

Latest verified result: **44 / 44 passed** in `30.27s`.

### Automated Coding Benchmark (`evals/runner.py`)

[`evals/tasks.json`](evals/tasks.json) contains **10 isolated coding tasks** across 5 categories (`bugfix`, `feature`, `refactor`, `multi-file`, `multi-step`). Each task runs the full `Agent` inside a clean temporary workspace and validates correctness with an automated verification command.

```bash
# Offline deterministic baseline (zero API calls)
python -m evals.runner --mode mock

# Live LLM evaluation against configured provider
python -m evals.runner --mode live
```

#### Summary Comparison (`mock` vs. `live`)

| Mode     | Model                                 |                    Pass@1                    |          Avg Turns          | Avg Latency |          Avg Tokens / Task          | Cache Hit Rate |          Tool Error Rate          |
| :------- | :------------------------------------ | :-------------------------------------------: | :-------------------------: | :---------: | :----------------------------------: | :-------------: | :-------------------------------: |
| `mock` | `mock-scripted`                     |          **10 / 10 (100.0%)**          |           `2.2`           |     —     |              `620.0`              |       —       |             `0.0%`             |
| `live` | `nvidia/nemotron-3.5-super-vl:free` | **8 / 10 (80.0%)** *(8 / 8 executed)* | `3.6` (`4.25` executed) | `15.00s` | `20,717.1` (`25,896.4` executed) | **55.8%** | **5.7%** (`2 / 35` calls) |

#### Live Per-Task Scorecard (`nvidia/nemotron-3.5-super-vl:free`, `temperature = 0.0`)

| Task                         | Category   | Difficulty |     Status     | Turns | Prompt Tokens | Completion Tokens | Cached Tokens | Total Tokens | Tools (Err) |  Time  |
| :--------------------------- | :--------- | :--------- | :------------: | :---: | :-----------: | :---------------: | :-----------: | :----------: | :---------: | :----: |
| `bugfix_off_by_one`        | bugfix     | easy       |      PASS      |   4   |    23,586    |        484        |    13,008    |    24,070    |    4 (0)    | 7.48s |
| `bugfix_division_zero`     | bugfix     | easy       |      PASS      |   4   |    23,339    |        429        |    13,008    |    23,768    |    4 (0)    | 6.63s |
| `feature_kv_parser`        | feature    | medium     |      PASS      |   4   |    23,720    |        759        |    13,008    |    24,479    |    4 (0)    | 9.02s |
| `refactor_slugify`         | refactor   | easy       |      PASS      |   4   |    23,208    |        572        |    13,008    |    23,780    |    4 (0)    | 14.96s |
| `multi_file_import_fix`    | multi-file | medium     |      PASS      |   6   |    37,071    |        824        |    21,680    |    37,895    |    7 (2)    | 13.59s |
| `json_nested_lookup`       | bugfix     | medium     |      PASS      |   4   |    23,820    |        625        |    13,008    |    24,445    |    4 (0)    | 8.73s |
| `async_retry_bug`          | bugfix     | medium     |      PASS      |   4   |    23,704    |        650        |    13,008    |    24,354    |    4 (0)    | 35.72s |
| `file_creation_validators` | feature    | easy       |      PASS      |   4   |    23,610    |        770        |    13,008    |    24,380    |    4 (0)    | 23.53s |
| `regex_log_parser`         | bugfix     | medium     | FAIL (`429`) |   1   |       0       |         0         |       0       |      0      |    0 (0)    | 15.02s |
| `shell_test_and_fix`       | multi-step | medium     | FAIL (`429`) |   1   |       0       |         0         |       0       |      0      |    0 (0)    | 15.30s |

#### Interpreting the Live Benchmark Results

- **8 / 8 (100%) Pass@1 on executed tasks:** Tasks 1–8 all passed on the first run. Tasks 9 and 10 (`regex_log_parser`, `shell_test_and_fix`) failed with `429 Rate limit exceeded: free-models-per-day` (`X-RateLimit-Limit: 50`, `X-RateLimit-Remaining: 0`) after earlier turns exhausted OpenRouter's free daily request quota—their `~15.0s` duration reflects `1s + 2s + 4s + 8s` exponential backoff retries.
- **Closed-loop error recovery:** On `multi_file_import_fix`, the agent hit `2` tool errors (`5.7%` overall tool error rate across `35` calls), inspected the error output, corrected itself across 2 extra turns, and passed verification.
- **KV prompt caching:** Reusing the static system prompt, AST repo map, and 13 tool schemas across turns yielded `112,736` cached tokens out of `202,058` prompt tokens (**55.8% cache hit rate**).

---

## Further Documentation & License

- [`ROADMAP.md`](ROADMAP.md) — Feature architecture plans and milestones
- [`EVALUATION_AND_RESUME_GUIDE.md`](EVALUATION_AND_RESUME_GUIDE.md) — Detailed metric definitions, resume bullet templates, and benchmark breakdown
- [`evals/README.md`](evals/README.md) — Running custom eval subsets, models, and scorecards
- [`LICENSE`](LICENSE) — MIT License
