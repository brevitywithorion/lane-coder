"""Minimal JSON-RPC 2.0 stdio MCP server exposing lane-coder tools to any MCP client."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from lane_coder import __version__
from lane_coder.agent import CodingAgent
from lane_coder.lanes import LaneLoader, merge_reports, parse_lane_names
from lane_coder.providers import create_provider

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_lanes",
        "description": "List the available lane packs with their summaries.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "inspect_lane",
        "description": "Return a lane's metadata, system prompt, and rules.",
        "inputSchema": {
            "type": "object",
            "properties": {"lane": {"type": "string", "description": "Lane name, for example general-python."}},
            "required": ["lane"],
        },
    },
    {
        "name": "review_project",
        "description": "Run one or more lanes' structural and pipeline reviewers on a workspace path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lane": {"type": "string", "description": "Lane name, or comma-separated lane names."},
                "lanes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of lane names to run together and merge.",
                },
                "workspace": {"type": "string", "description": "Path to the project folder to review."},
            },
            "required": ["workspace"],
        },
    },
    {
        "name": "run_task",
        "description": "Run the coding agent loop on a workspace with a chosen lane and provider.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lane": {"type": "string", "description": "Lane name."},
                "workspace": {"type": "string", "description": "Path to the project folder."},
                "task": {"type": "string", "description": "What the agent should do."},
                "provider": {
                    "type": "string",
                    "enum": ["mock", "openai", "anthropic", "gemini"],
                    "description": "LLM backend. Defaults to mock (offline, deterministic).",
                },
                "model": {"type": "string", "description": "Optional model override."},
                "max_steps": {"type": "integer", "description": "Maximum loop steps. Defaults to 12."},
                "trace_out": {"type": "string", "description": "Optional path to write run.json."},
            },
            "required": ["lane", "workspace", "task"],
        },
    },
]


class MCPError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class MCPServer:
    def __init__(self, lanes_dir: str | Path | None = None) -> None:
        self.loader = LaneLoader(lanes_dir)

    # ----- tool implementations -----
    def _workspace(self, raw: Any) -> Path:
        if not raw or not isinstance(raw, str):
            raise MCPError(-32602, "Missing required argument: workspace")
        path = Path(raw).expanduser().resolve()
        if not path.is_dir():
            raise MCPError(-32602, f"Workspace is not a directory: {raw}")
        return path

    def _lane(self, raw: Any):
        if not raw or not isinstance(raw, str):
            raise MCPError(-32602, "Missing required argument: lane")
        try:
            return self.loader.get(raw)
        except KeyError as exc:
            raise MCPError(-32602, str(exc).strip("\"'")) from exc

    def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "list_lanes":
            return {"lanes": [lane.summary() for lane in self.loader.list_lanes()]}
        if name == "inspect_lane":
            lane = self._lane(args.get("lane"))
            info = lane.summary()
            info.update({"system_prompt": lane.system_prompt, "rules": lane.rules_markdown})
            return info
        if name == "review_project":
            raw_lanes = args.get("lanes") if args.get("lanes") is not None else args.get("lane")
            try:
                names = parse_lane_names(raw_lanes)
            except ValueError as exc:
                raise MCPError(-32602, str(exc)) from exc
            if not names:
                raise MCPError(-32602, "Missing required argument: lane (or lanes)")
            lanes = [self._lane(n) for n in names]
            for lane in lanes:
                if lane.review_fn is None:
                    raise MCPError(-32602, f"Lane '{lane.name}' has no reviewer.")
            workspace = self._workspace(args.get("workspace"))
            reports = [lane.review_fn(workspace) for lane in lanes]
            return merge_reports(reports).to_dict()
        if name == "run_task":
            lane = self._lane(args.get("lane"))
            workspace = self._workspace(args.get("workspace"))
            task = args.get("task")
            if not task or not isinstance(task, str):
                raise MCPError(-32602, "Missing required argument: task")
            provider_name = str(args.get("provider") or "mock")
            try:
                provider = create_provider(provider_name, model=args.get("model"))
            except ValueError as exc:
                raise MCPError(-32602, str(exc)) from exc
            agent = CodingAgent(
                provider=provider,
                lane=lane,
                workspace=workspace,
                max_steps=int(args.get("max_steps") or 12),
                trace_out=args.get("trace_out"),
            )
            trace = agent.run(task)
            result = trace.to_dict()
            if lane.review_fn is not None:
                result["final_review"] = lane.review_fn(workspace).to_dict()
            return result
        raise MCPError(-32602, f"Unknown tool: {name}")

    # ----- JSON-RPC dispatch -----
    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}
        if req_id is None:
            return None  # notification, e.g. notifications/initialized
        try:
            if method == "initialize":
                wanted = str(params.get("protocolVersion") or PROTOCOL_VERSION)
                result: Any = {
                    "protocolVersion": wanted if wanted in SUPPORTED_PROTOCOLS else PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "lane-coder", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                name = str(params.get("name") or "")
                args = params.get("arguments") or {}
                try:
                    payload = self.call_tool(name, args)
                    result = {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}], "isError": False}
                except MCPError as exc:
                    if exc.message.startswith("Unknown tool"):
                        raise
                    result = {"content": [{"type": "text", "text": exc.message}], "isError": True}
            else:
                raise MCPError(-32601, f"Method not found: {method}")
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except MCPError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:  # noqa: BLE001
            # Log details locally, but never echo exception text (which can contain local paths) to the client.
            print(f"lane-coder MCP internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32603, "message": f"Internal error ({type(exc).__name__})."}}

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except json.JSONDecodeError:
                response: dict[str, Any] | None = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
            else:
                response = self.handle(request) if isinstance(request, dict) else {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid request"},
                }
            if response is not None:
                stdout.write(json.dumps(response) + "\n")
                stdout.flush()


def serve_stdio(lanes_dir: str | Path | None = None) -> None:
    MCPServer(lanes_dir).serve()
