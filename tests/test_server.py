"""Tests for the hosted web checker, HTTP review API, and remote MCP endpoint."""

from __future__ import annotations

import io
import json
import stat
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

from lane_coder.server import make_server

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LANE = "wow-forever-addon"


class Client:
    def __init__(self, base: str) -> None:
        self.base = base

    def request(self, path: str, data: bytes | None = None, content_type: str | None = None,
                method: str | None = None) -> tuple[int, bytes, dict[str, str]]:
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if content_type:
            req.add_header("Content-Type", content_type)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def json_post(self, path: str, payload) -> tuple[int, dict]:
        status, body, _ = self.request(path, json.dumps(payload).encode(), "application/json")
        return status, json.loads(body) if body else {}

    def rpc(self, method: str, params: dict | None = None, req_id: int | None = 1) -> tuple[int, dict]:
        msg: dict = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if req_id is not None:
            msg["id"] = req_id
        status, body, _ = self.request("/mcp", json.dumps(msg).encode(), "application/json")
        return status, json.loads(body) if body else {}


@pytest.fixture
def client():
    server = make_server("127.0.0.1", 0, LANE, rate_limit=1000)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Client(f"http://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def zip_fixture(name: str, prefix: str | None = None) -> bytes:
    root = FIXTURES / name
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                arc = path.relative_to(root).as_posix()
                zf.write(path, f"{prefix or name}/{arc}")
    return buf.getvalue()


def fixture_files(name: str) -> list[dict[str, str]]:
    root = FIXTURES / name
    return [
        {"path": p.relative_to(root).as_posix(), "content": p.read_text(encoding="utf-8", errors="replace")}
        for p in sorted(root.rglob("*")) if p.is_file()
    ]


def test_index_page(client: Client):
    status, body, headers = client.request("/")
    page = body.decode()
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    for needle in ["Code Checker", "Drop Folder or Zip", "GitHub Link", "Paste Code", "Choose Folder",
                   "Choose .zip", "webkitdirectory", "Check My Project", "Must Fix (Hard Rules)",
                   "Good Practice Tips (Optional)", "Copy Report for AI / Discord", "/api/review", "/mcp"]:
        assert needle in page, needle
    assert "__LANE_DATA__" not in page and "__TITLE__" not in page
    assert "WoW Forever Addon" in page  # title comes from lane metadata


def test_index_lane_query(client: Client):
    status, body, _ = client.request("/?lane=general-python")
    assert status == 200
    assert "General Python" in body.decode()


def test_healthz_and_lanes(client: Client):
    status, body, _ = client.request("/healthz")
    data = json.loads(body)
    assert status == 200 and data["ok"] is True
    assert data["default_lane"] == LANE
    assert LANE in data["lanes"] and "general-python" in data["lanes"]

    status, body, _ = client.request("/api/lanes")
    data = json.loads(body)
    assert status == 200
    names = {lane["name"] for lane in data["lanes"]}
    assert {LANE, "general-python"} <= names
    for lane in data["lanes"]:
        assert {"name", "description", "rule_summary"} <= set(lane)


def test_review_zip_buggy(client: Client):
    status, body, _ = client.request("/api/review", zip_fixture("wow-addon-buggy"), "application/zip")
    data = json.loads(body)
    assert status == 200
    assert data["passed"] is False
    assert data["lane"] == LANE
    rules = {f["rule_id"] for f in data["findings"] if f["severity"] == "error"}
    assert {f"WOW{i:03d}" for i in range(1, 12)} <= rules
    assert data["error_count"] >= 11
    assert "markdown_report" in data and "NEEDS FIXES" in data["markdown_report"]
    assert "Must Fix (Hard Rules)" in data["markdown_report"]


def test_review_zip_valid(client: Client):
    status, body, _ = client.request(f"/api/review?lane={LANE}", zip_fixture("wow-addon-valid"), "application/zip")
    data = json.loads(body)
    assert status == 200
    assert data["passed"] is True
    assert data["error_count"] == 0
    assert "PASS" in data["markdown_report"]


def test_review_json_files(client: Client):
    status, data = client.json_post("/api/review", {"lane": LANE, "files": fixture_files("wow-addon-buggy")})
    assert status == 200 and data["passed"] is False and data["error_count"] >= 11
    status, data = client.json_post("/api/review", {"files": fixture_files("wow-addon-valid")})
    assert status == 200 and data["passed"] is True and data["error_count"] == 0
    assert data["lane"] == LANE  # default lane


def test_review_single_pasted_file(client: Client):
    status, data = client.json_post("/api/review", {"files": [{"path": "Core.lua", "content": "local x = \n"}]})
    assert status == 200
    assert data["passed"] is False


@pytest.mark.parametrize("bad", ["../../evil.lua", "/etc/evil.lua", "a/../../evil.lua", "C:\\evil.lua", "..\\evil.lua"])
def test_zip_slip_rejected(client: Client, bad: str):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(bad, "print('x')")
    status, body, _ = client.request("/api/review", buf.getvalue(), "application/zip")
    assert status == 400, body
    assert not Path("/tmp/evil.lua").exists()


def test_zip_symlink_rejected(client: Client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link.lua")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    status, _, _ = client.request("/api/review", buf.getvalue(), "application/zip")
    assert status == 400


def test_zip_too_many_files(client: Client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(501):
            zf.writestr(f"f{i}.lua", "")
    status, _, _ = client.request("/api/review", buf.getvalue(), "application/zip")
    assert status == 413


def test_bad_zip(client: Client):
    status, _, _ = client.request("/api/review", b"not a zip", "application/zip")
    assert status == 400


@pytest.mark.parametrize("bad", ["../evil.lua", "/abs.lua", "a/../../b.lua"])
def test_inline_path_rejected(client: Client, bad: str):
    status, data = client.json_post("/api/review", {"files": [{"path": bad, "content": "x"}]})
    assert status == 400, data


def test_inline_too_many_files(client: Client):
    files = [{"path": f"f{i}.lua", "content": ""} for i in range(501)]
    status, _ = client.json_post("/api/review", {"files": files})
    assert status == 413


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/owner/repo",
    "file:///etc/passwd",
    "https://evil.example.com/owner/repo",
    "https://github.com.evil.com/owner/repo",
    "https://github.com/owner/repo/tree/main",
    "https://user@github.com/owner/repo",
    "git@github.com:owner/repo.git",
])
def test_github_url_ssrf_rejected(client: Client, url: str):
    status, data = client.json_post("/api/review", {"github_url": url})
    assert status == 400, (url, data)
    assert "GitHub" in data["error"]


def test_unknown_lane(client: Client):
    status, _ = client.json_post("/api/review", {"lane": "../x", "files": [{"path": "a.lua", "content": ""}]})
    assert status == 400
    status, _ = client.json_post("/api/review", {"lane": "nope", "files": [{"path": "a.lua", "content": ""}]})
    assert status == 400


def test_unsupported_content_type(client: Client):
    status, _, _ = client.request("/api/review", b"x", "text/plain")
    assert status == 415


def test_rate_limit_returns_429():
    server = make_server("127.0.0.1", 0, LANE, rate_limit=2, rate_window=60)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        c = Client(f"http://127.0.0.1:{server.server_address[1]}")
        payload = {"files": [{"path": "a.txt", "content": "hello"}]}
        codes = [c.json_post("/api/review", payload)[0] for _ in range(3)]
        assert codes == [200, 200, 429]
        assert c.request("/healthz")[0] == 200  # health checks are not limited
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_mcp_initialize_and_list(client: Client):
    status, data = client.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                             "clientInfo": {"name": "test", "version": "1"}})
    assert status == 200
    assert data["result"]["protocolVersion"] == "2025-03-26"
    assert "tools" in data["result"]["capabilities"]

    status, body, _ = client.request("/mcp", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode(),
                                     "application/json")
    assert status == 202 and body == b""

    status, data = client.rpc("tools/list")
    assert status == 200
    assert {t["name"] for t in data["result"]["tools"]} == {"list_lanes", "inspect_lane", "review_files"}


def test_mcp_tools_call(client: Client):
    status, data = client.rpc("tools/call", {"name": "list_lanes", "arguments": {}})
    assert status == 200 and data["result"]["isError"] is False
    assert data["result"]["structuredContent"]["default_lane"] == LANE

    status, data = client.rpc("tools/call", {"name": "inspect_lane", "arguments": {"lane": LANE}})
    assert "rules" in data["result"]["structuredContent"]

    status, data = client.rpc("tools/call", {"name": "review_files",
                                             "arguments": {"lane": LANE, "files": fixture_files("wow-addon-buggy")}})
    report = data["result"]["structuredContent"]
    assert status == 200 and report["passed"] is False and report["error_count"] >= 11
    assert "markdown_report" in report

    status, data = client.rpc("tools/call", {"name": "review_files",
                                             "arguments": {"files": fixture_files("wow-addon-valid")}})
    assert data["result"]["structuredContent"]["passed"] is True

    status, data = client.rpc("tools/call", {"name": "review_files",
                                             "arguments": {"github_url": "http://127.0.0.1/x"}})
    assert data["result"]["isError"] is True

    status, data = client.rpc("tools/call", {"name": "nope", "arguments": {}})
    assert data["error"]["code"] == -32602

    status, data = client.rpc("does/not/exist")
    assert data["error"]["code"] == -32601


def test_cors_preflight(client: Client):
    status, _, headers = client.request("/mcp", method="OPTIONS")
    assert status == 204
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert "POST" in headers["Access-Control-Allow-Methods"]


def test_temp_dirs_cleaned(client: Client, tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    client.request("/api/review", zip_fixture("wow-addon-valid"), "application/zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.lua", "x")
    client.request("/api/review", buf.getvalue(), "application/zip")
    assert list(tmp_path.iterdir()) == []



def test_index_script_tags_run_in_browser(client: Client, tmp_path):
    """Regression: literal '<\\/script>' in the raw HTML string left the JSON data block
    unclosed, so the browser swallowed the page script and no buttons worked."""
    import re
    import shutil
    import subprocess

    status, body, _ = client.request("/")
    page = body.decode()
    assert status == 200
    assert "<\\/script>" not in page

    data_blocks = re.findall(r'<script id="lane-data" type="application/json">(.*?)</script>', page, re.S)
    assert len(data_blocks) == 1
    data = json.loads(data_blocks[0])
    assert "active" in data and "lanes" in data

    main_blocks = re.findall(r"<script>(.*?)</script>", page, re.S)
    assert len(main_blocks) == 1
    js = main_blocks[0]
    assert "</script" not in js and "lane-data" in js
    # Exactly two opening script tags and two closing ones, each block closed normally.
    assert len(re.findall(r"<script\b", page)) == 2
    assert page.count("</script>") == 2
    assert 'window.addEventListener' in js and '"dragover", "drop"' in js

    node = shutil.which("node")
    if node:
        js_file = tmp_path / "page.js"
        js_file.write_text(js)
        proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
