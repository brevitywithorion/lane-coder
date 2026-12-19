from __future__ import annotations

import os

import json
import subprocess
import sys
from pathlib import Path

import pytest

from lane_coder.agent import CodingAgent, build_system_prompt, tool_sequence
from lane_coder.lanes import LaneLoader
from lane_coder.providers.mock import MockProvider
from lane_coder.types import LLMResponse, Message, ToolCall

ROOT = Path(__file__).resolve().parents[1]
LOADER = LaneLoader(ROOT / "lanes")


@pytest.mark.parametrize(
    "lane_name,fixture",
    [("general-python", "python-buggy"), ("wow-forever-addon", "wow-addon-buggy")],
)
def test_full_mock_loop_fixes_fixture(copy_fixture, tmp_path: Path, lane_name: str, fixture: str):
    lane = LOADER.get(lane_name)
    workspace = copy_fixture(fixture)
    assert not lane.review_fn(workspace).passed
    trace_path = tmp_path / "run.json"
    agent = CodingAgent(MockProvider(), lane, workspace, max_steps=12, trace_out=trace_path)
    trace = agent.run("Review the project and fix every lane finding.")

    assert trace.status == "completed"
    seq = tool_sequence(trace)
    assert seq[0] == "list_files"
    assert "review_project" in seq and "read_file" in seq and "edit_file" in seq
    assert seq.index("read_file") < seq.index("edit_file") < len(seq) - 1
    assert seq[-1] == "review_project"
    assert seq.count("review_project") == 2

    after = lane.review_fn(workspace)
    assert after.passed, after.format_text()

    data = json.loads(trace_path.read_text(encoding="utf-8"))
    for key in ["lane", "provider", "model", "workspace", "task", "started_at", "finished_at", "status", "final_answer", "steps"]:
        assert key in data
    assert data["status"] == "completed" and data["provider"] == "mock" and data["lane"] == lane_name
    assert len(data["steps"]) == 5


def test_system_prompt_includes_lane_rules():
    lane = LOADER.get("general-python")
    prompt = build_system_prompt(lane)
    assert "general-python" in prompt and "PY001" in prompt and lane.system_prompt[:20] in prompt


class EndlessToolProvider:
    name = "endless"
    model = "endless"

    def complete(self, messages, tools, system_prompt):
        return LLMResponse(text="looping", tool_calls=[ToolCall(id="x", name="list_files", arguments={})])


def test_max_steps_guard(copy_fixture):
    lane = LOADER.get("general-python")
    agent = CodingAgent(EndlessToolProvider(), lane, copy_fixture("python-valid"), max_steps=3)
    trace = agent.run("loop forever")
    assert trace.status == "max_steps"
    assert len(trace.steps) == 3


class EscapeProvider:
    name = "escape"
    model = "escape"

    def __init__(self):
        self.calls = 0
        self.outputs: list[str] = []

    def complete(self, messages, tools, system_prompt):
        self.calls += 1
        if self.calls == 1:
            return LLMResponse(
                text="try escape",
                tool_calls=[
                    ToolCall(id="e1", name="read_file", arguments={"path": "../../etc/hostname"}),
                    ToolCall(id="e2", name="edit_file", arguments={"path": "../evil.txt", "old_str": "", "new_str": "x"}),
                ],
            )
        self.outputs = [m.content for m in messages if m.role == "tool"]
        return LLMResponse(text="done")


def test_agent_loop_blocks_sandbox_escapes(copy_fixture, tmp_path: Path):
    provider = EscapeProvider()
    lane = LOADER.get("general-python")
    trace = CodingAgent(provider, lane, copy_fixture("python-valid")).run("escape")
    assert trace.status == "completed"
    assert len(provider.outputs) == 2
    assert all("Sandbox violation" in out for out in provider.outputs)
    assert not (tmp_path / "evil.txt").exists()


@pytest.mark.parametrize(
    "lane_name,fixture",
    [("general-python", "python-buggy"), ("wow-forever-addon", "wow-addon-buggy")],
)
def test_cli_run_mock_mode(copy_fixture, tmp_path: Path, lane_name: str, fixture: str):
    workspace = copy_fixture(fixture)
    trace_path = tmp_path / f"{lane_name}.json"
    proc = subprocess.run(
        [sys.executable, "-m", "lane_coder.cli", "run", "--lane", lane_name, "--workspace", str(workspace),
         "--task", "Fix all findings", "--provider", "mock", "--trace-out", str(trace_path), "--quiet"],
        cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert json.loads(trace_path.read_text(encoding="utf-8"))["status"] == "completed"


def test_wow_mock_loop_repairs_all_eleven_hard_rules(copy_fixture, tmp_path: Path):
    lane = LOADER.get("wow-forever-addon")
    workspace = copy_fixture("wow-addon-buggy")
    before = lane.review_fn(workspace)
    hard = {f.rule_id for f in before.findings if f.severity == "error"}
    assert {f"WOW{i:03d}" for i in range(1, 12)} <= hard, before.format_text()
    trace = CodingAgent(MockProvider(), lane, workspace, trace_out=tmp_path / "wow.json").run("Fix every finding")
    assert trace.status == "completed"
    after = lane.review_fn(workspace)
    assert after.passed and after.error_count == 0, after.format_text()
    assert json.loads((tmp_path / "wow.json").read_text(encoding="utf-8"))["status"] == "completed"
