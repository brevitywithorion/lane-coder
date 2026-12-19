"""Core Amp-style coding tools jailed to a WorkspaceSandbox."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Any, Callable

from lane_coder.lanes.models import LaneSpec
from lane_coder.sandbox import SandboxError, WorkspaceSandbox
from lane_coder.types import ToolSpec

BLOCKED_SHELL_PATTERNS = [
    r"\bsudo\b",
    r"\brm\s+-rf\s+/",
    r"\bgit\s+push\b",
    r"\bcurl\b",
    r"\bwget\b",
    r"\bssh\b",
    r"\bscp\b",
    r"\bchmod\s+777\b",
    r"\bmkfs\b",
    r"\bdd\s+if=",
]


# Only harmless process settings are passed to shell commands, never API keys or other secrets.
SHELL_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR")


def minimal_shell_env() -> dict[str, str]:
    return {key: os.environ[key] for key in SHELL_ENV_ALLOWLIST if key in os.environ}


@dataclass
class RegisteredTool:
    spec: ToolSpec
    handler: Callable[[dict[str, Any]], str]


class ToolRegistry:
    def __init__(
        self,
        sandbox: WorkspaceSandbox,
        lane: LaneSpec | None = None,
        shell_timeout_sec: int = 20,
    ) -> None:
        self.sandbox = sandbox
        self.lane = lane
        self.shell_timeout_sec = shell_timeout_sec
        self._tools: dict[str, RegisteredTool] = {}
        self._register_core_tools()
        if lane is not None and lane.review_fn is not None:
            self._register_lane_review_tool(lane)

    def specs(self) -> list[ToolSpec]:
        return [entry.spec for entry in self._tools.values()]

    def execute(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        entry = self._tools.get(name)
        if entry is None:
            return False, f"Unknown tool: {name}"
        try:
            output = entry.handler(arguments or {})
            return True, output
        except SandboxError as exc:
            return False, f"Sandbox violation: {exc}"
        except Exception as exc:  # noqa: BLE001
            return False, f"Tool error ({name}): {exc}"

    def register(self, spec: ToolSpec, handler: Callable[[dict[str, Any]], str]) -> None:
        self._tools[spec.name] = RegisteredTool(spec=spec, handler=handler)

    def _register_core_tools(self) -> None:
        self.register(
            ToolSpec(
                name="list_files",
                description="List files and directories inside the workspace.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative directory path inside the workspace. Defaults to '.'.",
                        }
                    },
                },
            ),
            self._list_files,
        )
        self.register(
            ToolSpec(
                name="read_file",
                description="Read a UTF-8 text file inside the workspace with line numbers.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Relative path to the file."},
                        "offset": {"type": "integer", "description": "1-based start line (optional)."},
                        "limit": {"type": "integer", "description": "Maximum lines to return (optional)."},
                    },
                    "required": ["path"],
                },
            ),
            self._read_file,
        )
        self.register(
            ToolSpec(
                name="edit_file",
                description=(
                    "Create or update a file inside the workspace. "
                    "When old_str is empty, writes new_str as the full file content (creating parent dirs). "
                    "Otherwise replaces exact occurrences of old_str with new_str."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Relative path to the file."},
                        "old_str": {"type": "string", "description": "Exact text to replace (empty to create/overwrite)."},
                        "new_str": {"type": "string", "description": "Replacement or new file content."},
                    },
                    "required": ["path", "old_str", "new_str"],
                },
            ),
            self._edit_file,
        )
        self.register(
            ToolSpec(
                name="search_files",
                description="Search text files inside the workspace using a regular expression.",
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "Regular expression pattern."},
                        "path": {"type": "string", "description": "Optional relative directory to scope search."},
                    },
                    "required": ["pattern"],
                },
            ),
            self._search_files,
        )
        self.register(
            ToolSpec(
                name="run_shell",
                description=(
                    "Run a shell command with the workspace root as its working directory "
                    "(for tests, linters, compilers). The command is not OS-sandboxed: it runs with the "
                    "current user's permissions, with a small blocklist and a minimal environment."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {"type": "string", "description": "Shell command to run inside the workspace root."},
                    },
                    "required": ["command"],
                },
            ),
            self._run_shell,
        )

    def _register_lane_review_tool(self, lane: LaneSpec) -> None:
        def _review(_args: dict[str, Any]) -> str:
            assert lane.review_fn is not None
            report = lane.review_fn(self.sandbox.root)
            return json.dumps(report.to_dict(), indent=2)

        self.register(
            ToolSpec(
                name="review_project",
                description=f"Run the '{lane.name}' lane's structural and pipeline review checks on the workspace.",
                parameters={"type": "object", "properties": {}},
            ),
            _review,
        )

    def _list_files(self, args: dict[str, Any]) -> str:
        rel = args.get("path") or "."
        target = self.sandbox.resolve(rel)
        if not target.is_dir():
            raise ValueError(f"Not a directory: {rel}")
        items: list[str] = []
        for path in sorted(target.rglob("*")):
            if any(part.startswith(".") or part == "__pycache__" for part in path.relative_to(self.sandbox.root).parts):
                continue
            rel_item = self.sandbox.relpath(path)
            items.append(f"{rel_item}/" if path.is_dir() else rel_item)
        return json.dumps(items, indent=2)

    def _read_file(self, args: dict[str, Any]) -> str:
        target = self.sandbox.resolve(args["path"])
        if not target.is_file():
            raise FileNotFoundError(f"File not found: {args['path']}")
        lines = target.read_text(encoding="utf-8").splitlines()
        offset = max(1, int(args.get("offset") or 1))
        limit = int(args.get("limit") or len(lines) or 1)
        selected = lines[offset - 1 : offset - 1 + limit]
        return "\n".join(f"{idx:>4} | {line}" for idx, line in enumerate(selected, start=offset))

    def _edit_file(self, args: dict[str, Any]) -> str:
        target = self.sandbox.resolve(args["path"])
        old_str = str(args.get("old_str", ""))
        new_str = str(args.get("new_str", ""))
        if old_str == "":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_str, encoding="utf-8")
            return f"Wrote {self.sandbox.relpath(target)} ({len(new_str)} chars)."
        if not target.is_file():
            raise FileNotFoundError(f"Cannot replace in missing file: {args['path']}")
        content = target.read_text(encoding="utf-8")
        count = content.count(old_str)
        if count == 0:
            raise ValueError(f"old_str not found in {args['path']}")
        if count > 1:
            raise ValueError(f"old_str matched {count} times in {args['path']}; provide a more specific snippet.")
        updated = content.replace(old_str, new_str, 1)
        target.write_text(updated, encoding="utf-8")
        return f"Updated {self.sandbox.relpath(target)}."

    def _search_files(self, args: dict[str, Any]) -> str:
        regex = re.compile(str(args["pattern"]))
        base = self.sandbox.resolve(args.get("path") or ".")
        matches: list[str] = []
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if any(part.startswith(".") or part == "__pycache__" for part in path.relative_to(self.sandbox.root).parts):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for idx, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    matches.append(f"{self.sandbox.relpath(path)}:{idx}: {line.strip()}")
                    if len(matches) >= 100:
                        return "\n".join(matches)
        return "\n".join(matches) if matches else "No matches found."

    def _run_shell(self, args: dict[str, Any]) -> str:
        command = str(args.get("command") or "").strip()
        if not command:
            raise ValueError("Empty command.")
        for pat in BLOCKED_SHELL_PATTERNS:
            if re.search(pat, command):
                raise SandboxError(f"Command blocked by shell safety policy: {command}")
        proc = subprocess.run(
            command,
            shell=True,
            cwd=str(self.sandbox.root),
            capture_output=True,
            text=True,
            timeout=self.shell_timeout_sec,
            env=minimal_shell_env(),
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        parts = [f"exit_code: {proc.returncode}"]
        if out:
            parts.append(f"stdout:\n{out}")
        if err:
            parts.append(f"stderr:\n{err}")
        return "\n".join(parts)
