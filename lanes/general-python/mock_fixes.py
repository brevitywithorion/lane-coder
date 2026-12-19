"""Deterministic mock-mode fixes for the general-python fixture defects."""

from __future__ import annotations

from lane_coder.types import ToolCall


def plan_fixes(findings: list[dict]) -> list[dict]:
    """Return edit_file tool call specs that repair known planted defects."""
    calls: list[ToolCall] = []
    rule_ids = {f.get("rule_id") for f in findings}


    if "PY001" in rule_ids:
        target = next((f["file"] for f in findings if f.get("rule_id") == "PY001"), "app.py")
        calls.append(
            ToolCall(
                id="mock_fix_py",
                name="edit_file",
                arguments={
                    "path": target,
                    "old_str": "def add(a, b)\n    return a + b",
                    "new_str": "def add(a, b):\n    return a + b",
                },
            )
        )
        return [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in calls]
