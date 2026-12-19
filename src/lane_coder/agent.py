"""Amp-style inner loop: inference, tool execution, repeat, trace."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from lane_coder.lanes.models import LaneSpec
from lane_coder.providers.base import LLMProvider
from lane_coder.sandbox import WorkspaceSandbox
from lane_coder.tools import ToolRegistry
from lane_coder.types import Message, RunTrace, StepRecord

CORE_INSTRUCTIONS = """You are lane-coder, a careful coding agent working inside one sandboxed workspace.
Use the tools to inspect files, run the lane reviewer (review_project), make small targeted edits,
and re-run the reviewer to verify your changes. Never read or write outside the workspace.
When the task is done, reply with a short plain-English summary and no tool calls."""


def build_system_prompt(lane: LaneSpec) -> str:
    """Compose the system prompt from core instructions plus the lane's prompt and rules."""
    parts = [CORE_INSTRUCTIONS, f"# Active lane: {lane.name} ({lane.title})"]
    if lane.system_prompt:
        parts.append(lane.system_prompt.strip())
    if lane.rules_markdown:
        parts.append("# Lane rules\n\n" + lane.rules_markdown.strip())
    return "\n\n".join(parts)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CodingAgent:
    def __init__(
        self,
        provider: LLMProvider,
        lane: LaneSpec,
        workspace: str | Path,
        max_steps: int = 12,
        trace_out: str | Path | None = None,
        verbose: bool = False,
    ) -> None:
        self.provider = provider
        self.lane = lane
        self.sandbox = WorkspaceSandbox(workspace)
        self.tools = ToolRegistry(self.sandbox, lane=lane)
        self.max_steps = max(1, int(max_steps))
        self.trace_out = Path(trace_out) if trace_out else None
        self.verbose = verbose
        self.system_prompt = build_system_prompt(lane)

    def _log(self, text: str) -> None:
        if self.verbose:
            print(text)

    def run(self, task: str) -> RunTrace:
        started = _now()
        messages: list[Message] = [Message(role="user", content=task)]
        steps: list[StepRecord] = []
        usage_total: dict[str, int] = {}
        status = "max_steps"
        final_answer = ""

        for step in range(1, self.max_steps + 1):
            try:
                response = self.provider.complete(messages, self.tools.specs(), self.system_prompt)
            except Exception as exc:  # noqa: BLE001
                status = "error"
                final_answer = f"Provider error: {exc}"
                steps.append(StepRecord(step=step, assistant_text=final_answer, tool_calls=[], tool_results=[]))
                break

            for key, value in (response.usage or {}).items():
                usage_total[key] = usage_total.get(key, 0) + int(value)

            messages.append(Message(role="assistant", content=response.text, tool_calls=list(response.tool_calls)))
            self._log(f"[step {step}] assistant: {response.text}")

            if not response.tool_calls:
                status = "completed"
                final_answer = response.text
                steps.append(StepRecord(step=step, assistant_text=response.text, tool_calls=[], tool_results=[]))
                break

            results: list[dict] = []
            for call in response.tool_calls:
                ok, output = self.tools.execute(call.name, call.arguments)
                results.append({"tool_call_id": call.id, "name": call.name, "ok": ok, "output": output})
                messages.append(
                    Message(
                        role="tool",
                        content=output,
                        tool_call_id=call.id,
                        tool_name=call.name,
                    )
                )
                self._log(f"[step {step}] {call.name}({json.dumps(call.arguments)}) -> ok={ok}")

            steps.append(
                StepRecord(
                    step=step,
                    assistant_text=response.text,
                    tool_calls=[{"id": c.id, "name": c.name, "arguments": c.arguments} for c in response.tool_calls],
                    tool_results=results,
                )
            )
        else:
            final_answer = f"Stopped after reaching max_steps={self.max_steps} without a final answer."

        trace = RunTrace(
            lane=self.lane.name,
            provider=getattr(self.provider, "name", type(self.provider).__name__),
            model=getattr(self.provider, "model", ""),
            workspace=str(self.sandbox.root),
            task=task,
            started_at=started,
            finished_at=_now(),
            status=status,
            final_answer=final_answer,
            steps=steps,
        )
        if self.trace_out is not None:
            self.write_trace(trace, self.trace_out)
        return trace

    @staticmethod
    def write_trace(trace: RunTrace, path: str | Path) -> Path:
        out = Path(path)
        if out.parent and not out.parent.exists():
            out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(trace.to_dict(), indent=2) + "\n", encoding="utf-8")
        return out


def tool_sequence(trace: RunTrace) -> list[str]:
    """Flat list of tool names in call order, handy for tests and summaries."""
    names: list[str] = []
    for step in trace.steps:
        names.extend(call["name"] for call in step.tool_calls)
    return names
