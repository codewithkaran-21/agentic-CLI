# Automated Tests & Eval Benchmark Harness

## Running Unit & Integration Tests

```bash
python -m pytest -v
```

Tests cover utilities, config loading, all built-in tools, tool discovery, MCP registration, approval policies & feedback steering, shadow Git checkpoints (`/undo`, `/redo`, `/restore`), context compaction/pruning, loop detection, and the eval runner.

## Running the Eval Benchmark Harness

Each task in `evals/tasks.json` runs in an isolated temporary workspace, invokes the `Agent` loop, runs an automated verification command, and measures **Pass@1**, **average turns**, **wall-clock latency**, **token/cache usage**, and **tool error rate**.

### 1. Offline Scripted Baseline (`--mode mock`)
Validates the full agent + tool registry + filesystem + verifier pipeline with zero API cost:

```bash
python -m evals.runner --mode mock
```

### 2. Live LLM Benchmark (`--mode live`)
Evaluates your configured model (via `.env` / `.ai-agent/config.toml`) against the coding tasks:

```bash
python -m evals.runner --mode live
python -m evals.runner --mode live --model gpt-4o-mini --limit 5
python -m evals.runner --mode live --task bugfix_off_by_one --task shell_test_and_fix
```

Scorecards are written to `evals/results/latest.json` and `evals/results/latest.md`.
