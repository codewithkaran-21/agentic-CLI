# Evaluation Results, Metric Meanings & Resume Guide

This guide explains the live benchmark results for **agentic-CLI**, what every metric means in plain terms, whether the results are strong enough for a resume, and ready-to-use resume bullet points.

---

## 1. Verdict: Are These Results Good Enough for Your Resume?

**Yes — with clear, honest framing.**

Here is why this immediately stands out to recruiters and engineering interviewers:
- Most AI/LLM portfolio projects are simple chat wrappers with **zero tests** and **no evaluation metrics**.
- Your repository has **42 passing automated `pytest` tests** (covering tools, safety/path boundaries, redaction, repo map, diagnostics, shadow Git checkpoints, and agent loop behavior) **plus** a **10-task isolated coding benchmark** measuring Pass@1, token efficiency, prompt cache hit rate, tool error recovery, and latency.
- On the live run (`nvidia/nemotron-3.5-super-vl:free` via OpenRouter), the agent passed **8/8 (100%)** of all tasks that executed before hitting OpenRouter's free-tier daily quota (`429` error on tasks 9–10), giving **8/10 (80.0%)** overall Pass@1—and even self-recovered from 2 tool errors on a multi-file bugfix (`multi_file_import_fix`).

### One Important Resume Tip (Credibility)
Never round `8/10` up to "100%" without context—interviewers love honesty and systems awareness:
- **Right now:** Say *"80% Pass@1 across a 10-task coding benchmark (8/8 on non-rate-limited tasks)"* or re-run after your OpenRouter daily quota resets (or on a paid/higher-limit model) so all 10/10 tasks execute cleanly.
- **Even stronger:** Expanding `evals/tasks.json` to 20–25 tasks and adding parallel read-only tool calls gives you an even more impressive before/after optimization story (e.g., *"reduced avg turns from 4.25 to X and token usage by Y%"*).

---

## 2. Full Live Evaluation Results

- **Model:** `nvidia/nemotron-3.5-super-vl:free` (`temperature = 0.0`, via `https://openrouter.ai/api/v1`)
- **Test Suite (`pytest -v`):** **42 / 42 passed** (`24.56s`)
- **Offline Harness Baseline (`evals.runner --mode mock`):** **10 / 10 passed (100.0%)**, `avg_turns = 2.2`, `avg_tokens = 620.0`, `tool_error_rate = 0.0%`
- **Live Benchmark (`evals.runner --mode live`):**

| Metric | Overall (10 tasks) | Executed Only (8 tasks, excl. `429`) |
| :--- | :---: | :---: |
| **Pass@1 Rate** | **8 / 10 (80.0%)** | **8 / 8 (100.0%)** |
| **Avg Turns / Task** | `3.6` | `4.25` |
| **Avg Latency / Task** | `15.00s` | `14.96s` |
| **Total Tokens** | `207,171` | `207,171` |
| **Avg Tokens / Task** | `20,717.1` | `25,896.4` |
| **Prompt Tokens** | `202,058` | `202,058` |
| **Completion Tokens** | `5,113` | `5,113` |
| **Cached Tokens** | `112,736` | `112,736` |
| **Prompt Cache Hit Rate** | **55.8%** | **55.8%** |
| **Tool Calls (Errors)** | `35 (2)` | `35 (2)` |
| **Tool Error Rate** | **5.7%** | **5.7%** |

### Per-Task Breakdown

| Task ID | Category | Difficulty | Status | Turns | Prompt Tokens | Completion Tokens | Cached Tokens | Total Tokens | Tools (Err) | Time (s) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `bugfix_off_by_one` | bugfix | easy | PASS | 4 | 23,586 | 484 | 13,008 | 24,070 | 4 (0) | 7.48 |
| `bugfix_division_zero` | bugfix | easy | PASS | 4 | 23,339 | 429 | 13,008 | 23,768 | 4 (0) | 6.63 |
| `feature_kv_parser` | feature | medium | PASS | 4 | 23,720 | 759 | 13,008 | 24,479 | 4 (0) | 9.02 |
| `refactor_slugify` | refactor | easy | PASS | 4 | 23,208 | 572 | 13,008 | 23,780 | 4 (0) | 14.96 |
| `multi_file_import_fix` | multi-file | medium | PASS | 6 | 37,071 | 824 | 21,680 | 37,895 | 7 (2) | 13.59 |
| `json_nested_lookup` | bugfix | medium | PASS | 4 | 23,820 | 625 | 13,008 | 24,445 | 4 (0) | 8.73 |
| `async_retry_bug` | bugfix | medium | PASS | 4 | 23,704 | 650 | 13,008 | 24,354 | 4 (0) | 35.72 |
| `file_creation_validators` | feature | easy | PASS | 4 | 23,610 | 770 | 13,008 | 24,380 | 4 (0) | 23.53 |
| `regex_log_parser` | bugfix | medium | FAIL (`429`) | 1 | 0 | 0 | 0 | 0 | 0 (0) | 15.02 |
| `shell_test_and_fix` | multi-step | medium | FAIL (`429`) | 1 | 0 | 0 | 0 | 0 | 0 (0) | 15.30 |

---

## 3. What Each Metric Means (For Interviews)

- **Pass@1 (`80.0%` overall / `8/8` executed):**
  The percentage of coding tasks solved correctly on the **first automated attempt**, verified by running real Python test scripts in an isolated temporary workspace—without human hints.
  - *Why tasks 9 & 10 failed:* Both hit OpenRouter's free-tier daily cap (`429 Rate limit exceeded: free-models-per-day`, `X-RateLimit-Limit: 50`, `X-RateLimit-Remaining: 0`) after ~38 requests from earlier tasks. The `~15.0s` runtime on those two tasks comes from exponential backoff (`1s + 2s + 4s + 8s = 15s`) before aborting cleanly.

- **Avg Turns / Task (`3.6` overall / `4.25` executed):**
  One "turn" is one LLM round-trip. A typical 4-turn trajectory is:
  1. Turn 1: Read the file (`read_file`)
  2. Turn 2: Apply the fix (`edit` or `write_file`)
  3. Turn 3: Run the verification test (`shell`)
  4. Turn 4: Summarize the completed fix
  Lower turns = lower latency and lower cost.

- **Prompt / Completion / Cached Tokens & Cache Hit Rate (`55.8%`):**
  - **Prompt tokens (`202,058`):** All input tokens sent across turns (system prompt + AST repo map + 13 tool schemas + conversation history).
  - **Completion tokens (`5,113`):** Tokens generated by the model (only ~2.5% of total tokens—typical for coding agents because context dominates cost).
  - **Cached tokens (`112,736`) & Cache Hit Rate (`55.8%`):** Because the system prompt, repo map, and tool schemas stay identical across turns 1 -> 4, OpenRouter/provider KV-caching reused `13,008` tokens per 4-turn task (`21,680` on the 6-turn task), cutting repeated prompt input processing by more than half.

- **Tool Calls & Tool Error Rate (`35` calls, `2` errors = `5.7%`):**
  Measures how reliably the model generates valid tool arguments and edits. The only 2 errors happened in `multi_file_import_fix` (e.g., an edit mismatch or failed check), and the agent read the error output, adjusted in 2 extra turns, and still passed the task. This proves **closed-loop error recovery**.

- **Wall-Clock Latency (`14.96s` avg on executed tasks):**
  Total end-to-end time from sending the prompt to finishing verification—mostly dominated by external LLM API response time (`6.6s` to `35.7s`).

---

## 4. Resume Bullet Points (Ready to Use)

### Option A: Compact 3-Bullet Project Section (Best for 1-Page Resumes)
> **Agentic-CLI** — *Python, AsyncIO, OpenAI/OpenRouter API, Pydantic, Rich, Docker, Git*
> - Engineered a terminal-first autonomous coding agent in Python with streaming tool calling (`read`, `edit`, `write`, `grep`, `glob`, `shell`, `MCP`, subagents), AST repo-map injection, and automated post-edit syntax diagnostics.
> - Built isolated **shadow Git workspace checkpoints** (`/undo`, `/redo`, `/restore`), interactive human-in-the-loop diff approval with feedback steering, workspace path jailing, optional Docker container sandboxing, and central secret redaction.
> - Created a 42-test `pytest` suite and an isolated 10-task coding evaluation harness measuring Pass@1, token efficiency, and tool reliability—achieving **80% overall Pass@1 (8/8 on non-rate-limited tasks)** with a **55.8% prompt cache hit rate** and **5.7% tool error rate** (with automatic multi-turn error recovery).

### Option B: AI Systems / Agent Engineering Focus (4 Bullets)
> - **Autonomous Agent Runtime:** Designed an iterative streaming LLM agent loop (`AsyncOpenAI`) supporting 13+ built-in/discovered tools, MCP servers, context compaction, loop detection, and an AST-based repository map within a configurable token budget.
> - **Fault-Tolerant State & Rollback:** Implemented an isolated bare-Git snapshot engine (`GIT_DIR`/`GIT_WORK_TREE`) for atomic `/undo`, `/redo`, and `/restore` across both conversation memory and workspace files without polluting the user's `.git` history.
> - **Execution Safety & Guardrails:** Enforced strict workspace path jails, sensitive-file protection (`.env`, keys), central regex/env secret redaction on all tool outputs, and configurable Docker sandboxing (`--network none`, CPU/memory/PID caps).
> - **Automated Evaluation & Testing:** Built an isolated task-execution benchmark and `42`-test `pytest` suite tracking Pass@1, turns/task, KV-cache hit rate, and tool-error recovery; achieved **8/8 Pass@1 on executed tasks** (8/10 overall due to free-tier API quota limits), `4.25` avg turns, and `55.8%` prompt cache reuse.

### Option C: Short 2-Line Version (If Tight on Space)
> - Built **Agentic-CLI**, an async Python coding agent with streaming tool use, MCP support, AST repo mapping, isolated shadow-Git `/undo` rollback, Docker sandboxing, and automatic secret redaction.
> - Verified with **42 `pytest` tests** and a 10-task coding benchmark achieving **8/8 Pass@1 on executed tasks** (`80%` overall before free-tier quota limits), `55.8%` prompt cache hit rate, and `5.7%` tool error rate.

---

## 5. Quick Next Step to Get a Clean 10/10 Uninterrupted Run

When your OpenRouter daily free quota resets (or if you switch to a higher-limit model), re-run the benchmark in one shot:

```powershell
# Re-run just the 2 rate-limited tasks:
.\.venv\Scripts\python.exe -m evals.runner --mode live --task regex_log_parser --task shell_test_and_fix

# Or run the full 10-task benchmark cleanly:
.\.venv\Scripts\python.exe -m evals.runner --mode live
```
