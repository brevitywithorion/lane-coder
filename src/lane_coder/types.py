"""Shared data types for the agent loop, tools, providers, and traces."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    tool_call_id: str
    name: str
    output: str
    ok: bool = True


@dataclass
class Message:
    role: str  # "system", "user", "assistant", "tool"
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)


@dataclass
class StepRecord:
    step: int
    assistant_text: str
    tool_calls: list[dict[str, Any]]
    tool_results: list[dict[str, Any]]


@dataclass
class RunTrace:
    lane: str
    provider: str
    model: str
    workspace: str
    task: str
    started_at: str
    finished_at: str
    status: str  # "completed", "max_steps", "error"
    final_answer: str
    steps: list[StepRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
