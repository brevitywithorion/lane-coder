"""Deterministic offline MockProvider for zero-cost testing and canonical demos."""

from __future__ import annotations

import json

from lane_coder.types import LLMResponse, Message, ToolCall, ToolSpec


class MockProvider:
    """Drives a real read -> review -> edit -> re-check loop offline with zero API keys."""

    name = "mock"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or "mock-deterministic-v1"

    def complete(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
    ) -> LLMResponse:
        tool_names = {t.name for t in tools}
        tool_results = [m for m in messages if m.role == "tool"]

        # Step 1: inspect workspace files and run the lane's structural reviewer.
        if not tool_results:
            calls = [ToolCall(id="mock_1", name="list_files", arguments={"path": "."})]
            if "review_project" in tool_names:
                calls.append(ToolCall(id="mock_2", name="review_project", arguments={}))
            return LLMResponse(
                text="Inspecting workspace layout and running lane review checks.",
                tool_calls=calls,
                model=self.model,
            )

        # Look at the latest review_project output.
        review_outputs = [m.content for m in tool_results if m.tool_name == "review_project"]
        latest_review = None
        if review_outputs:
            try:
                latest_review = json.loads(review_outputs[-1])
            except json.JSONDecodeError:
                latest_review = None

        # If the latest review already passed, finish cleanly.
        if latest_review and latest_review.get("passed") is True:
            return LLMResponse(
                text=(
                    f"Completed task in lane '{latest_review.get('lane')}'. "
                    f"All structural and pipeline checks pass (0 errors)."
                ),
                tool_calls=[],
                model=self.model,
            )

        # Step 2: if we haven't read the failing file yet, read it first.
        read_results = [m for m in tool_results if m.tool_name == "read_file"]
        edit_results = [m for m in tool_results if m.tool_name == "edit_file"]

        if latest_review and not read_results:
            findings = latest_review.get("findings") or []
            target_file = next((f["file"] for f in findings if f.get("file") and f["file"] != "."), None)
            if target_file:
                return LLMResponse(
                    text=f"Found {len(findings)} issue(s). Reading {target_file} to prepare a minimal fix.",
                    tool_calls=[ToolCall(id="mock_3", name="read_file", arguments={"path": target_file})],
                    model=self.model,
                )

        # Step 3: apply targeted fixes for known fixture defects, then re-run review.
        if latest_review and not edit_results:
            lane = latest_review.get("lane", "")
            calls = self._plan_fixes(lane, latest_review.get("findings") or [])
            if calls:
                return LLMResponse(
                    text=f"Applying {len(calls)} targeted fix(es) for lane '{lane}'.",
                    tool_calls=calls,
                    model=self.model,
                )

        # Step 4: after editing, re-run review_project once to verify the fixes.
        if edit_results and len(review_outputs) < 2 and "review_project" in tool_names:
            return LLMResponse(
                text="Re-running lane structural review to verify all fixes.",
                tool_calls=[ToolCall(id="mock_recheck", name="review_project", arguments={})],
                model=self.model,
            )

        return LLMResponse(
            text="Finished inspecting the workspace in mock mode.",
            tool_calls=[],
            model=self.model,
        )

    @staticmethod
    def _plan_fixes(lane: str, findings: list[dict]) -> list[ToolCall]:
        """Ask the lane's optional mock_fixes.py for deterministic fixture repairs."""
        import importlib.util

        from lane_coder.lanes import LaneLoader

        try:
            lane_dir = LaneLoader().get(lane).directory
        except KeyError:
            return []
        fixes_path = lane_dir / "mock_fixes.py"
        if not fixes_path.is_file():
            return []
        spec = importlib.util.spec_from_file_location(f"lane_coder_mock_fixes_{lane.replace('-', '_')}", fixes_path)
        if spec is None or spec.loader is None:
            return []
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        plan = getattr(module, "plan_fixes", None)
        if plan is None:
            return []
        return [
            ToolCall(id=str(item["id"]), name=str(item["name"]), arguments=dict(item.get("arguments") or {}))
            for item in plan(findings)
        ]
