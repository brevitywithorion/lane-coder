from __future__ import annotations

import os
from pathlib import Path

import pytest

from lane_coder.sandbox import SandboxError, WorkspaceSandbox
from lane_coder.tools import ToolRegistry


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "inside.txt").write_text("hello\n", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("secret outside\n", encoding="utf-8")
    return ws


def test_allows_paths_inside_workspace(workspace: Path):
    sb = WorkspaceSandbox(workspace)
    assert sb.resolve("inside.txt") == (workspace / "inside.txt").resolve()
    assert sb.resolve("sub/new.txt").parent == (workspace / "sub").resolve()
    assert sb.resolve(str(workspace / "inside.txt")).name == "inside.txt"


def test_blocks_dotdot_traversal(workspace: Path):
    sb = WorkspaceSandbox(workspace)
    with pytest.raises(SandboxError):
        sb.resolve("../outside.txt")
    with pytest.raises(SandboxError):
        sb.resolve("sub/../../outside.txt")


def test_blocks_absolute_escape(workspace: Path):
    sb = WorkspaceSandbox(workspace)
    with pytest.raises(SandboxError):
        sb.resolve("/etc/passwd")
    with pytest.raises(SandboxError):
        sb.resolve(str(workspace.parent / "outside.txt"))


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks not supported")
def test_blocks_symlink_escape(workspace: Path):
    link = workspace / "escape_link.txt"
    link.symlink_to(workspace.parent / "outside.txt")
    sb = WorkspaceSandbox(workspace)
    with pytest.raises(SandboxError):
        sb.resolve("escape_link.txt")
    dir_link = workspace / "escape_dir"
    dir_link.symlink_to(workspace.parent)
    with pytest.raises(SandboxError):
        sb.resolve("escape_dir/outside.txt")


def test_tools_refuse_reads_and_edits_outside_workspace(workspace: Path):
    registry = ToolRegistry(WorkspaceSandbox(workspace))
    for bad in ["../outside.txt", "/etc/hostname", str(workspace.parent / "outside.txt")]:
        ok, out = registry.execute("read_file", {"path": bad})
        assert not ok and "Sandbox violation" in out
        ok, out = registry.execute("edit_file", {"path": bad, "old_str": "", "new_str": "pwned"})
        assert not ok and "Sandbox violation" in out
    assert (workspace.parent / "outside.txt").read_text(encoding="utf-8") == "secret outside\n"


def test_missing_workspace_root_rejected(tmp_path: Path):
    with pytest.raises(SandboxError):
        WorkspaceSandbox(tmp_path / "does-not-exist")
