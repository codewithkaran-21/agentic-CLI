from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class EvalTask:
    id: str
    category: str
    difficulty: str
    description: str
    prompt: str
    files: dict[str, str]
    verify_command: str
    max_turns: int = 12
    timeout_sec: int = 60
    mock_turns: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EvalTask:
        return cls(
            id=data["id"],
            category=data["category"],
            difficulty=data.get("difficulty", "medium"),
            description=data["description"],
            prompt=data["prompt"],
            files=data["files"],
            verify_command=data["verify_command"],
            max_turns=data.get("max_turns", 12),
            timeout_sec=data.get("timeout_sec", 60),
            mock_turns=data.get("mock_turns", []),
        )


@dataclass
class EvalTaskResult:
    task_id: str
    category: str
    difficulty: str
    passed: bool
    turns: int
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    total_tokens: int
    tool_calls: int
    tool_errors: int
    wall_time_sec: float
    verify_exit_code: int
    verify_output: str = ""
    agent_error: str | None = None


@dataclass
class EvalSuiteSummary:
    mode: str
    model: str
    total_tasks: int
    passed_tasks: int
    pass_rate: float
    avg_turns: float
    avg_wall_time_sec: float
    total_tokens: int
    avg_tokens_per_task: float
    cache_hit_rate: float
    total_tool_calls: int
    total_tool_errors: int
    tool_error_rate: float
    by_category: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class EvalSuiteReport:
    timestamp: str
    summary: EvalSuiteSummary
    results: list[EvalTaskResult]

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "summary": asdict(self.summary),
            "results": [asdict(r) for r in self.results],
        }
