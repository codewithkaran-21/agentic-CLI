# Feature Roadmap & Architecture Guide

This document explains each high-impact feature planned for **agentic-CLI**, why it matters for real-world reliability and resume impact, how it works under the hood, and the exact file-by-file plan to implement it in this codebase.

---

## Status Overview

| # | Feature | Status | Primary Impact |
| :--- | :--- | :--- | :--- |
| 1 | Automated Eval & Benchmark Harness + CI | Planned | Measurable pass rates, token/latency metrics |
| 2 | Git-Backed File Checkpoints (`/undo`, `/redo`, `/restore`) & Rejection Feedback | Implemented | Atomic disk + chat rollback, human-in-the-loop steering |
| 3 | AST / Tree-sitter Repo Map & Post-Edit Diagnostics Loop | Planned | Lower token usage, self-healing syntax/lint verification |
| 4 | Real Execution Sandboxing (Docker) & Secret Redaction | Planned | Container isolation, workspace path jail, zero key leaks |
| 5 | Parallel Read-Only Tools, Multi-Model Routing & Telemetry | Planned | Lower wall-clock latency, cost control, OpenTelemetry traces |
| 6 | Packaging (`pyproject.toml`), Cleanup & Demo Polish | Planned | Clean `pip install -e .`, standard module names, portfolio polish |

---

## 1. Automated Eval & Benchmark Harness + CI

### What It Is & Why It Matters
Right now there is no `tests/` directory, `pytest` suite, or automated benchmark. Without tests and benchmarks, changes are verified manually and you have no quantifiable metrics for a resume.

Adding a test suite + coding benchmark harness gives you hard numbers such as:
> *"Built an evaluation harness across 25 coding tasks, improving task completion rate from X% to Y% while reducing token usage by Z%."*

### How It Can Be Done
1. **Unit & Integration Test Suite (`tests/`):**
   - Test deterministic components with `pytest` and `pytest-asyncio`: tools (`read_file`, `write_file`, `edit`, `grep`, `glob`, `list_dir`, `shell`, `memory`, `todos`), `ApprovalManager`, `ContextManager` pruning/compaction formatting, `LoopDetector`, `PresistenceManager`, `ShadowGitManager`, and `Agent._agentic_loop` with a mocked `LLMClient`.
   - Run `pytest` + `ruff` automatically on every push via GitHub Actions (`.github/workflows/ci.yml`).
2. **Agent Eval Harness (`evals/`):**
   - Define 15–30 reproducible coding tasks in JSON/YAML (each specifying a fixture repo, prompt, and verification command like `pytest -q`).
   - For each task, copy the fixture into an isolated temporary directory, run `Agent.run(task.prompt)`, execute the verifier, and record:
     - `passed` (bool)
     - `turns` (`agent.session.turn_count`)
     - `prompt_tokens`, `completion_tokens`, `cached_tokens`, `total_tokens`
     - `wall_time_sec` and tool error count
   - Output a Markdown + JSON scorecard so you can compare prompt/model/tool changes objectively.

### What We Will Do
| File | Planned Change |
| :--- | :--- |
| `tests/test_tools.py` | Unit tests for all built-in tools and validation edge cases |
| `tests/test_safety_and_checkpoints.py` | Tests for `ApprovalManager`, `ShadowGitManager`, `/undo`, `/redo`, `/restore` |
| `tests/test_agent_loop.py` | End-to-end tests of `Agent` and `ContextManager` with mocked streaming responses |
| `evals/tasks/*.json` + `evals/runner.py` | Reproducible coding benchmark runner outputting pass@1, turns, latency, and token metrics |
| `.github/workflows/ci.yml` | GitHub Actions workflow running `ruff` and `pytest` |

---

## 2. Git-Backed File Checkpoints (`/undo`, `/redo`, `/restore`) & Rejection Feedback

**Status:** Implemented (commit `1a7e585`).

### What Was Built
- **Shadow Git Repository (`agent/checkpoints.py` — `ShadowGitManager`):**
  Uses an isolated bare Git repository under `get_data_dir() / "shadow_git" / <workspace_hash>` with `GIT_DIR`, `GIT_WORK_TREE`, and `GIT_INDEX_FILE` so workspace files can be snapshotted (`git add -A` -> `git write-tree` -> `git commit-tree`) and restored (`git read-tree --reset -u` + `git clean -fd`) without touching the user's `.git` history or deleting `.env`/`.venv`.
- **Atomic Rollback (`agent/presistence.py`, `agent/session.py`, `agent/agent.py`, `main.py`):**
  - `Agent` takes a pre-prompt snapshot (with `git_commit_sha`) lazily before the first mutating tool executes and pushes it onto `Session._undo_stack`.
  - `/undo`, `/redo`, `/checkpoint [name]`, and `/restore <checkpoint_id>` restore both disk files and conversation state atomically.
- **Rejection with Feedback (`tool/base.py`, `saftey/approval.py`, `tool/register.py`, `ui/tui.py`):**
  - `TUI.handle_confirmation` returns `ConfirmationResponse(approved, reason)` allowing `[y]es / [n]o / [f]eedback (or typing a reason directly)`.
  - `ToolRegistry.invoke` returns the rejection reason to the model as a tool result so the agent adapts on the next turn.

---

## 3. AST / Tree-sitter Repo Map & Post-Edit Diagnostics Loop

### What It Is & Why It Matters
Currently the agent explores code using text search (`grep`, `glob`, `list_dir`, `read_file`). On larger repositories, reading full files wastes context tokens, and syntax/type mistakes aren't caught until the agent manually runs a command.

### How It Can Be Done
1. **AST / Tree-sitter Repo Map (`context/repo_map.py`):**
   - Walk source files (excluding `.git`, `.venv`, `node_modules`, etc.) and extract top-level symbols (classes, methods, function signatures, imports) using Python's built-in `ast` module (for `.py`) and/or `tree-sitter` (for JS/TS/Go/Rust).
   - Rank files by relevance/import references and format a compact structural outline within a configurable token budget (e.g., 1,500–2,000 tokens).
   - Inject the repo map into the system prompt in `prompts/system.py` or expose a `repo_map` tool so the agent sees the whole codebase structure at a glance.
2. **Post-Edit Auto-Diagnostics Loop (`tool/builtin/edit_file.py`, `tool/builtin/write_file.py`, `tool/register.py`):**
   - Right after `edit` or `write_file` succeeds, run a fast language-appropriate checker on the modified file (e.g., `python -m py_compile` / `ruff check --output-format json` for `.py`, `tsc --noEmit` if configured for `.ts`).
   - If diagnostics are found, append them directly to `ToolResult.output` (e.g., `[Diagnostics] line 42: undefined name 'foo'`), allowing the model to fix its own mistake in the very next turn before returning to the user.

### What We Will Do
| File | Planned Change |
| :--- | :--- |
| `context/repo_map.py` | Build AST/Tree-sitter symbol extractor + token-budgeted repo map generator |
| `prompts/system.py` & `agent/session.py` | Generate and inject the repo map during `Session.initialize()` |
| `tool/diagnostics.py` | Lightweight runner for fast syntax/lint checks (`py_compile`, `ruff`, etc.) |
| `tool/builtin/edit_file.py` & `write_file.py` | Attach post-edit diagnostics to `ToolResult` when issues are detected |

---

## 4. Real Execution Sandboxing (Docker) & Secret Redaction

### What It Is & Why It Matters
Currently `saftey/approval.py` relies on regex blocklists (`DANGEROUS_PATTERNS`), `tool/builtin/shell.py` runs commands directly on the host OS, `utils/paths.py` allows paths outside `config.cwd`, and read-only tools (`read_file`, `grep`, `glob`, `list_dir`) skip confirmation—meaning `.env` or external sensitive files can be read and sent to the LLM.

### How It Can Be Done
1. **Docker / Container Sandbox Mode (`tool/builtin/shell.py`, `config/config.py`):**
   - Add `SandboxConfig` (`mode = "host" | "docker"`, `image`, `network_enabled = False`, `memory_limit = "512m"`, `cpus = 1.0`, `pids_limit = 64`, `fallback_to_host = False`).
   - In `"docker"` mode, `ShellTool` executes commands via:
     ```bash
     docker run --rm --init --name agentic-sandbox-<uuid> \
       --network none --memory 512m --cpus 1.0 --pids-limit 64 \
       --cap-drop ALL --security-opt no-new-privileges \
       -v <cwd>:/workspace -w /workspace \
       <image> /bin/sh -c "<command>"
     ```
   - Mask `.env` inside the container (`-v <empty_file>:/workspace/.env:ro`) so `cat .env` cannot read real keys.
   - On `asyncio.TimeoutError`, explicitly run `docker rm -f <container_name>` so timed-out containers don't linger.
2. **Workspace Path Jail & Protected File Rules (`utils/paths.py`, `tool/builtin/*`):**
   - Add `resolve_workspace_path(base, path, allow_outside=False)` that resolves symlinks and enforces `resolved.is_relative_to(base.resolve())`.
   - Add `is_protected_path(path, blocked_patterns)` blocking direct access to `.env`, `.env.*`, `*.pem`, `*.key`, etc.
   - Apply both checks across `read_file`, `write_file`, `edit_file`, `list_dir`, `glob`, `grep`, and `shell` (`params.cwd`).
3. **Central Output Secret Redaction (`saftey/redactor.py`, `tool/register.py`):**
   - Before any `ToolResult` leaves `ToolRegistry.invoke(...)` (going to `ContextManager`, `HookSystem`, or `TUI`), run `SecretRedactor.scrub_result(result)`:
     - **Env literal matching:** Scrub values of sensitive env vars (`*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSWORD*`, length >= 8) -> `[REDACTED:<VAR_NAME>]`.
     - **Regex credential detectors:** Scrub OpenAI/OpenRouter (`sk-...`), GitHub (`ghp_...`, `github_pat_...`), AWS (`AKIA...`), JWT/Bearer tokens, PEM private keys, and DB URLs with embedded passwords.

### What We Will Do
| File | Planned Change |
| :--- | :--- |
| `saftey/redactor.py` | Implement `SecretRedactor` (env literal + regex pattern scrubbing) |
| `config/config.py` | Add `SandboxConfig` and `SecurityConfig` models |
| `utils/paths.py` | Add `WorkspaceEscapeError`, `resolve_workspace_path()`, and `is_protected_path()` |
| `tool/builtin/*.py` | Enforce path jail and protected file rules on all file/dir/shell tools |
| `tool/builtin/shell.py` | Implement `_execute_docker()` with resource caps, network isolation, `.env` masking, and timeout cleanup |
| `tool/register.py` & `ui/tui.py` | Scrub all tool outputs in `invoke()` and show redaction/sandbox indicators in the UI |

---

## 5. Parallel Read-Only Tools, Multi-Model Routing & Telemetry

### What It Is & Why It Matters
- In `agent/agent.py`, multiple tool calls in a single turn execute sequentially one after another, increasing latency when exploring 5–10 files.
- Compaction (`context/compaction.py`) and read-only subagents (`tool/subagents.py`) currently use the same primary model as heavy coding turns, increasing cost.
- `TokenUsage` tracks `cached_tokens` (`client/response.py`) and `opentelemetry-api` is installed in `.venv`, but there is no per-turn cost/latency trace export.

### How It Can Be Done
1. **Parallel Read-Only Tool Execution (`agent/agent.py`):**
   - Partition `tool_calls` in a turn: if all calls in a batch (or consecutive read-only calls where `not tool.is_mutating(args)`) are non-mutating, execute them concurrently using `asyncio.gather(...)` while preserving original order for `ToolResultMessage` and UI `TOOL_CALL_FINISH` events.
   - Keep mutating tools (`edit`, `write_file`, `shell`) sequential so file edits never race against each other.
2. **Task-Based Model Routing (`config/config.py`, `client/llm_client.py`, `context/compaction.py`, `tool/subagents.py`):**
   - Add optional `fast_model: str | None` (e.g. for `ChatCompactor` and `CODEBASE_INVESTIGATOR`) and pass `model` override to `LLMClient.chat_completion(..., model=...)`.
3. **Structured Tracing & Cost Telemetry (`utils/telemetry.py`, `agent/agent.py`, `main.py`):**
   - Emit structured JSONL run traces (and optional OpenTelemetry spans) recording per-turn latency, model name, token breakdown (`prompt`, `completion`, `cached`), estimated cost, and tool duration/success rate.
   - Surface total session cost and cache hit % in `/stats`.

### What We Will Do
| File | Planned Change |
| :--- | :--- |
| `agent/agent.py` | Batch non-mutating tool calls concurrently via `asyncio.gather` |
| `config/config.py` & `client/llm_client.py` | Support `fast_model` routing override in `chat_completion` |
| `context/compaction.py` & `tool/subagents.py` | Route summarization and read-only investigation subagents to `fast_model` when configured |
| `utils/telemetry.py` & `agent/session.py` | Record per-turn latency/token/cost telemetry and expose summary metrics in `/stats` |

---

## 6. Packaging, Codebase Cleanup & Portfolio Polish

### What It Is & Why It Matters
When an engineer or recruiter opens your GitHub repo, clean project packaging, consistent naming, and clear documentation immediately signal production discipline.

### How It Can Be Done & What We Will Do
| Item | Planned Change |
| :--- | :--- |
| `pyproject.toml` | Declare project metadata, pinned dependencies, `[project.scripts]` entry point (`agentic-cli = "main:main"`), `pytest` & `ruff` config |
| Rename typos across modules | `saftey/` -> `safety/`, `agent/presistence.py` -> `agent/persistence.py`, `devloper_instructions` -> `developer_instructions`, `increament_turn` -> `increment_turn` |
| `README.md` | Add updated architecture diagram (reflecting checkpoints, sandbox, repo map, evals), terminal demo GIF (`vhs`/`asciinema`), and benchmark results table |
