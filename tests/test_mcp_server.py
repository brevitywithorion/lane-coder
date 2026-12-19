from __future__ import annotations

import os

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


class StdioClient:
    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "lane_coder.cli", "mcp"],
            cwd=str(ROOT),
            env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.next_id = 0

    def send(self, payload: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        assert line, f"server closed stdout: {self.proc.stderr.read() if self.proc.stderr else ''}"
        response = json.loads(line)
        assert response["id"] == self.next_id
        return response

    def notify(self, method: str) -> None:
        self.send({"jsonrpc": "2.0", "method": method})

    def call_tool(self, name: str, arguments: dict | None = None) -> tuple[dict, bool]:
        response = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        assert "result" in response, response
        result = response["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            return {"error": text}, True
        return json.loads(text), False

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


@pytest.fixture
def client():
    c = StdioClient()
    yield c
    c.close()


def test_mcp_stdio_initialize_and_all_tools(client: StdioClient, tmp_path: Path):
    init = client.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                         "clientInfo": {"name": "pytest", "version": "0"}})
    assert init["result"]["serverInfo"]["name"] == "lane-coder"
    assert "tools" in init["result"]["capabilities"]
    client.notify("notifications/initialized")

    listed = client.request("tools/list")
    names = {t["name"] for t in listed["result"]["tools"]}
    assert names == {"list_lanes", "inspect_lane", "review_project", "run_task"}

    lanes, err = client.call_tool("list_lanes")
    assert not err
    assert {"general-python", "wow-forever-addon"} <= {l["name"] for l in lanes["lanes"]}

    info, err = client.call_tool("inspect_lane", {"lane": "wow-forever-addon"})
    assert not err
    assert info["name"] == "wow-forever-addon" and "WOW006" in info["rules"] and info["system_prompt"]

    review, err = client.call_tool("review_project", {"lane": "wow-forever-addon", "workspace": str(FIXTURES / "wow-addon-buggy")})
    assert not err and review["passed"] is False
    assert {"WOW001", "WOW002", "WOW003", "WOW004", "WOW005", "WOW006"} <= {f["rule_id"] for f in review["findings"]}

    valid, err = client.call_tool("review_project", {"lane": "general-python", "workspace": str(FIXTURES / "python-valid")})
    assert not err and valid["passed"] is True

    workspace = tmp_path / "wow-copy"
    shutil.copytree(FIXTURES / "wow-addon-buggy", workspace)
    trace_path = tmp_path / "mcp-run.json"
    run, err = client.call_tool(
        "run_task",
        {"lane": "wow-forever-addon", "workspace": str(workspace), "task": "Fix all findings",
         "provider": "mock", "trace_out": str(trace_path)},
    )
    assert not err
    assert run["status"] == "completed"
    assert run["final_review"]["passed"] is True
    assert json.loads(trace_path.read_text(encoding="utf-8"))["status"] == "completed"


def test_mcp_error_handling(client: StdioClient):
    client.request("initialize")
    missing = client.request("tools/call", {"name": "inspect_lane", "arguments": {"lane": "nope"}})
    assert missing["result"]["isError"] is True
    unknown = client.request("tools/call", {"name": "does_not_exist", "arguments": {}})
    assert unknown["error"]["code"] == -32602
    bad_method = client.request("resources/list")
    assert bad_method["error"]["code"] == -32601
    assert client.request("ping")["result"] == {}
