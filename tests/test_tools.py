from __future__ import annotations

import json
from pathlib import Path

import pytest

from lane_coder.lanes import LaneLoader
from lane_coder.sandbox import WorkspaceSandbox
from lane_coder.tools import ToolRegistry

LANES = Path(__file__).resolve().parents[1] / "lanes"


@pytest.fixture
def registry(tmp_path: Path) -> ToolRegistry:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("def main():\n    return 'needle'\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    return ToolRegistry(WorkspaceSandbox(tmp_path))


def test_core_tool_names(registry: ToolRegistry):
    assert {s.name for s in registry.specs()} == {"list_files", "read_file", "edit_file", "search_files", "run_shell"}


def test_lane_adds_review_tool(tmp_path: Path):
    lane = LaneLoader(LANES).get("general-python")
    registry = ToolRegistry(WorkspaceSandbox(tmp_path), lane=lane)
    assert "review_project" in {s.name for s in registry.specs()}


def test_list_files(registry: ToolRegistry):
    ok, out = registry.execute("list_files", {"path": "."})
    assert ok
    items = json.loads(out)
    assert "README.md" in items and "src/main.py" in items


def test_read_file_with_line_numbers(registry: ToolRegistry):
    ok, out = registry.execute("read_file", {"path": "src/main.py"})
    assert ok
    assert "1 | def main():" in out and "2 |     return 'needle'" in out
    ok, out = registry.execute("read_file", {"path": "src/main.py", "offset": 2, "limit": 1})
    assert ok and out.startswith("   2 |")


def test_edit_file_create_and_replace(registry: ToolRegistry):
    ok, out = registry.execute("edit_file", {"path": "pkg/new.py", "old_str": "", "new_str": "x = 1\n"})
    assert ok and "Wrote pkg/new.py" in out
    ok, out = registry.execute("edit_file", {"path": "pkg/new.py", "old_str": "x = 1", "new_str": "x = 2"})
    assert ok
    ok, out = registry.execute("read_file", {"path": "pkg/new.py"})
    assert "x = 2" in out
    ok, out = registry.execute("edit_file", {"path": "pkg/new.py", "old_str": "missing", "new_str": "y"})
    assert not ok and "not found" in out


def test_edit_file_rejects_ambiguous_match(registry: ToolRegistry):
    registry.execute("edit_file", {"path": "dup.txt", "old_str": "", "new_str": "a\na\n"})
    ok, out = registry.execute("edit_file", {"path": "dup.txt", "old_str": "a", "new_str": "b"})
    assert not ok and "2 times" in out


def test_search_files(registry: ToolRegistry):
    ok, out = registry.execute("search_files", {"pattern": "needle"})
    assert ok and "src/main.py:2" in out
    ok, out = registry.execute("search_files", {"pattern": "nothing-here-xyz"})
    assert ok and out == "No matches found."


def test_run_shell_runs_inside_workspace(registry: ToolRegistry):
    ok, out = registry.execute("run_shell", {"command": "pwd && ls"})
    assert ok and "exit_code: 0" in out and "README.md" in out
    assert str(registry.sandbox.root) in out


@pytest.mark.parametrize("command", ["curl https://example.com", "git push origin main", "sudo ls", "wget http://x", "rm -rf /"])
def test_run_shell_blocks_dangerous_commands(registry: ToolRegistry, command: str):
    ok, out = registry.execute("run_shell", {"command": command})
    assert not ok and "blocked" in out


def test_unknown_tool(registry: ToolRegistry):
    ok, out = registry.execute("launch_rocket", {})
    assert not ok and "Unknown tool" in out
