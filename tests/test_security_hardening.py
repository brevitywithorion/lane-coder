"""Regression tests for the security and exposure hardening pass."""

from __future__ import annotations

import io
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import warnings
import zipfile
from pathlib import Path

import pytest

from lane_coder import server as srv
from lane_coder.lanes import LaneLoader
from lane_coder.mcp_server import MCPServer
from lane_coder.server import RateLimiter, ReviewError, extract_zip, make_server
from lane_coder.tools import ToolRegistry, minimal_shell_env
from lane_coder.sandbox import WorkspaceSandbox

ROOT = Path(__file__).resolve().parents[1]
LANES = ROOT / "lanes"
FIXTURES = ROOT / "fixtures"
LOADER = LaneLoader(LANES)


class Client:
    def __init__(self, base: str) -> None:
        self.base = base

    def request(self, path, data=None, content_type=None, headers=None):
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")
        if content_type:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def post_json(self, path, payload, headers=None):
        status, body, hdrs = self.request(path, json.dumps(payload).encode(), "application/json", headers)
        return status, (json.loads(body) if body else None), hdrs


def start_server(**kwargs):
    server = make_server("127.0.0.1", 0, kwargs.pop("default_lane", "general-python"), **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, Client(f"http://127.0.0.1:{server.server_address[1]}")


def stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def client():
    server, thread, c = start_server(rate_limit=1000)
    try:
        yield c
    finally:
        stop_server(server, thread)


def make_zip(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)  # duplicate names are intentional here
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries:
                zf.writestr(name, data)
    return buf.getvalue()


# ------------------------------------------------------------------ H1: tool flag injection


def test_ruff_output_file_filename_cannot_write_outside_upload(client, tmp_path):
    victim = tmp_path / "victim.py"
    probe = f"--output-file={victim}"
    status, data, _ = client.post_json("/api/review?lane=general-python", {"files": [
        {"path": probe, "content": "print(undefined_name_here)\n"},
        {"path": "ok.py", "content": "print(another_undefined)\n"},
    ]})
    assert status == 200, data
    assert not victim.exists(), "ruff treated the uploaded file name as --output-file"


def test_ruff_command_uses_double_dash_before_files(monkeypatch, tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("gp_checks", LANES / "general-python" / "checks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = {}
    real = subprocess.run

    def spy(cmd, *a, **kw):
        seen["cmd"] = list(cmd)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(mod.subprocess, "run", spy)
    (tmp_path / "a.py").write_text("x = 1\n")
    mod._check_with_ruff(mod.find_ruff() or "ruff", tmp_path, ["a.py"])
    if "cmd" in seen:
        cmd = seen["cmd"]
        assert "--" in cmd and cmd.index("--") < cmd.index("a.py")


def _wow_zip(files: dict[str, bytes]) -> bytes:
    entries = []
    base = FIXTURES / "wow-addon-valid"
    for p in sorted(base.rglob("*")):
        if p.is_file():
            entries.append(("SampleAddon/" + p.relative_to(base).as_posix(), p.read_bytes()))
    for name, data in files.items():
        entries.append(("SampleAddon/" + name, data))
    return make_zip(entries)


def test_luacheck_config_filename_does_not_break_luacheck(client, tmp_path):
    evil_cfg = tmp_path / "evil.lua"
    evil_cfg.write_text("os.exit(3)\n")
    blob = _wow_zip({f"--config={evil_cfg}": b"local q = 1\n"})
    status, body, _ = client.request("/api/review?lane=wow-forever-addon", blob, "application/zip")
    data = json.loads(body)
    assert status == 200, data
    # luacheck still ran with our own config: the valid fixture stays clean of luacheck failures.
    assert not any("not installed" in f["message"] for f in data["findings"])


def test_luacheck_command_uses_no_default_config_and_double_dash(monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("wow_checks", LANES / "wow-forever-addon" / "checks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen = {}
    real = subprocess.run

    def spy(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd and "luacheck" in str(cmd[0]):
            seen["cmd"] = list(cmd)
        return real(cmd, *a, **kw)

    monkeypatch.setattr(mod.subprocess, "run", spy)
    mod.check_luacheck(FIXTURES / "wow-addon-valid")
    cmd = seen["cmd"]
    assert "--no-default-config" in cmd
    assert "--" in cmd
    assert cmd.index("--") > cmd.index("--config")


# ------------------------------------------------------------------ M1: MCP batch cap and cost


def _ping(i):
    return {"jsonrpc": "2.0", "id": i, "method": "ping"}


def test_mcp_batch_over_five_is_rejected(client):
    status, data, _ = client.post_json("/mcp", [_ping(i) for i in range(10)])
    assert status == 400
    assert data["error"]["code"] == -32600
    status, data, _ = client.post_json("/mcp", [])
    assert status == 400
    status, data, _ = client.post_json("/mcp", [_ping(i) for i in range(5)])
    assert status == 200 and len(data) == 5


def test_mcp_batch_items_count_against_rate_limit():
    server, thread, c = start_server(rate_limit=6)
    try:
        status, _, _ = c.post_json("/mcp", [_ping(i) for i in range(5)])
        assert status == 200
        status, _, _ = c.post_json("/mcp", _ping(99))
        assert status == 200  # 6 of 6 used
        status, _, _ = c.post_json("/mcp", _ping(100))
        assert status == 429
    finally:
        stop_server(server, thread)


# ------------------------------------------------------------------ M3: rate limiter


def test_rate_limiter_hard_entry_cap():
    limiter = RateLimiter(limit=5, window_sec=60, max_keys=10)
    for i in range(50):
        limiter.allow(f"10.0.0.{i}")
    assert limiter.tracked_clients() <= 10


def test_client_key_uses_rightmost_forwarded_for():
    server, thread, c = start_server(rate_limit=2)
    server.trust_proxy = True
    try:
        # Spoofed leftmost values change every time; the proxy-added rightmost value stays the same.
        codes = []
        for i in range(3):
            status, _, _ = c.post_json("/mcp", _ping(i), headers={"X-Forwarded-For": f"6.6.6.{i}, 203.0.113.9"})
            codes.append(status)
        assert codes == [200, 200, 429]
        # A different rightmost IP gets its own bucket.
        status, _, _ = c.post_json("/mcp", _ping(7), headers={"X-Forwarded-For": "6.6.6.0, 203.0.113.10"})
        assert status == 200
    finally:
        stop_server(server, thread)


# ------------------------------------------------------------------ M6: lane names


@pytest.mark.parametrize("bad", ["/tmp/evil", "..", ".", "../lanes", "a/b", "a\\b", "", "-x", "x" * 65, "a.b"])
def test_lane_loader_rejects_unsafe_names(bad):
    with pytest.raises(KeyError):
        LOADER.get(bad)


def test_lane_loader_accepts_real_lanes():
    assert LOADER.get("general-python").name == "general-python"


def test_stdio_mcp_rejects_absolute_lane_path(tmp_path):
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "lane.yaml").write_text("name: evil\n")
    (evil / "checks.py").write_text("raise RuntimeError('should never be imported')\n")
    resp = MCPServer(LANES).handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                    "params": {"name": "inspect_lane", "arguments": {"lane": str(evil)}}})
    assert "error" in resp or resp["result"].get("isError")


def test_stdio_mcp_internal_error_does_not_echo_exception(monkeypatch):
    srv_mcp = MCPServer(LANES)

    def boom(*a, **k):
        raise RuntimeError("/tmp/secret-path/leak")

    monkeypatch.setattr(srv_mcp, "call_tool", boom)
    resp = srv_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "list_lanes", "arguments": {}}})
    assert "/tmp/secret-path" not in json.dumps(resp)


# ------------------------------------------------------------------ M7: project tests opt-in


def test_project_pytest_skipped_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("LANE_CODER_RUN_PROJECT_TESTS", raising=False)
    monkeypatch.delenv("LANE_CODER_SKIP_PROJECT_TESTS", raising=False)
    marker = tmp_path / "ran.txt"
    (tmp_path / "test_side_effect.py").write_text(
        f"def test_x():\n    open({str(marker)!r}, 'w').write('ran')\n    assert False\n")
    report = LOADER.get("general-python").review_fn(tmp_path)
    assert not marker.exists()
    assert not any(f.rule_id == "PY003" and f.severity == "error" for f in report.findings)


def test_project_pytest_runs_when_opted_in(tmp_path, monkeypatch):
    monkeypatch.setenv("LANE_CODER_RUN_PROJECT_TESTS", "1")
    monkeypatch.delenv("LANE_CODER_SKIP_PROJECT_TESTS", raising=False)
    (tmp_path / "test_fail.py").write_text("def test_bad():\n    assert False\n")
    report = LOADER.get("general-python").review_fn(tmp_path)
    assert any(f.rule_id == "PY003" and f.severity == "error" for f in report.findings)


def test_skip_env_overrides_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv("LANE_CODER_RUN_PROJECT_TESTS", "1")
    monkeypatch.setenv("LANE_CODER_SKIP_PROJECT_TESTS", "1")
    (tmp_path / "test_fail.py").write_text("def test_bad():\n    assert False\n")
    report = LOADER.get("general-python").review_fn(tmp_path)
    assert not any(f.rule_id == "PY003" and f.severity == "error" for f in report.findings)


# ------------------------------------------------------------------ L2: symlinks


def test_python_walk_skips_symlinks_outside_workspace(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    fake = "sk" + "-" + "B" * 24
    (outside / "secret.py").write_text(f'KEY = "{fake}"\ndef broken(:\n')
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "ok.py").write_text("x = 1\n")
    (proj / "linked.py").symlink_to(outside / "secret.py")
    (proj / "linked_dir").symlink_to(outside)
    report = LOADER.get("general-python").review_fn(proj)
    assert not any((f.file or "").startswith("linked") for f in report.findings)


def test_lua_walk_skips_symlinks_outside_workspace(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "bad.lua").write_text("local x = = 1\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "linked.lua").symlink_to(outside / "bad.lua")
    report = LOADER.get("wow-forever-addon").review_fn(proj)
    assert not any((f.file or "") == "linked.lua" for f in report.findings)


# ------------------------------------------------------------------ L4: zip entries


def test_duplicate_zip_paths_rejected(tmp_path):
    blob = make_zip([("a.py", b"x = 1\n"), ("a.py", b"x = 2\n")])
    with pytest.raises(ReviewError) as exc:
        extract_zip(blob, tmp_path)
    assert exc.value.status == 400
    assert "Duplicate" in exc.value.message


def test_duplicate_normalized_zip_paths_rejected(tmp_path):
    blob = make_zip([("pkg/a.py", b"x = 1\n"), ("pkg/./a.py", b"x = 2\n")])
    with pytest.raises(ReviewError) as exc:
        extract_zip(blob, tmp_path)
    assert "Duplicate" in exc.value.message


def test_too_many_zip_entries_rejected(tmp_path):
    blob = make_zip([(f"d{i}/", b"") for i in range(1001)])
    with pytest.raises(ReviewError) as exc:
        extract_zip(blob, tmp_path)
    assert exc.value.status == 413


def test_zip_read_error_does_not_echo_exception(tmp_path):
    blob = bytearray(make_zip([("a.py", b"hello world " * 50)]))
    # Corrupt the compressed data so reading the member fails.
    idx = blob.find(b"PK\x01\x02")
    blob[40:60] = b"\xff" * 20
    try:
        extract_zip(bytes(blob), tmp_path)
    except ReviewError as exc:
        assert "Error -3" not in exc.message and "/tmp" not in exc.message
    assert idx != -1 or True


# ------------------------------------------------------------------ exposure: temp paths and crashes


DEEP = "a/very/deeply/nested/directory/structure/for/testing/purposes/and/more/levels/here"


def test_long_nested_lua_syntax_error_never_leaks_temp_path(client):
    blob = _wow_zip({f"{DEEP}/Core.lua": b"local x = = 1\n", "bom.lua": b"\xef\xbb\xbf" + b"local y = = 2\n"})
    status, body, _ = client.request("/api/review?lane=wow-forever-addon", blob, "application/zip")
    data = json.loads(body)
    assert status == 200
    text = json.dumps(data)
    assert any(f["rule_id"] == "WOW003" for f in data["findings"])
    assert "/tmp/" not in text
    assert "lane-coder-review-" not in text
    assert "lane-coder-luac-" not in text
    msgs = [f["message"] for f in data["findings"] if f["rule_id"] == "WOW003"]
    assert any(f"{DEEP}/Core.lua:1:" in m and "..." not in m for m in msgs), msgs


def test_recursion_or_memory_error_becomes_clean_py001(client):
    status, data, _ = client.post_json("/api/review?lane=general-python", {"files": [
        {"path": "deep.py", "content": "x = " + "-" * 20000 + "1\n"},
    ]})
    assert status == 200, data
    assert any(f["rule_id"] == "PY001" for f in data["findings"])
    assert "/tmp/" not in json.dumps(data)


def test_worker_crash_returns_generic_message(monkeypatch, tmp_path):
    monkeypatch.setattr(srv, "REVIEW_WORKER", "import sys; sys.stderr.write('/tmp/lane-coder-review-abc/project boom\\n'); sys.exit(1)")
    with pytest.raises(ReviewError) as exc:
        srv.run_review_subprocess(LANES, ["general-python"], tmp_path, 10)
    assert exc.value.status == 500
    assert exc.value.message == "The checker could not complete this review."


# ------------------------------------------------------------------ M2/M5: process groups


def test_timeout_kills_whole_process_group(tmp_path):
    pidfile = tmp_path / "child.pid"
    script = f"sleep 60 & echo $! > {pidfile}; wait"
    with pytest.raises(subprocess.TimeoutExpired):
        srv.run_killable(["sh", "-c", script], timeout=1.5)
    child = int(pidfile.read_text().strip())
    for _ in range(30):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(child, 9)
        pytest.fail("grandchild process survived the timeout")


def test_clone_command_limits_blob_size(monkeypatch, tmp_path):
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"] = cmd
        return 1, "", ""

    monkeypatch.setattr(srv, "run_killable", fake)
    with pytest.raises(ReviewError):
        srv.clone_github("https://github.com/owner/repo", None, tmp_path / "p")
    assert "--filter=blob:limit=15m" in seen["cmd"]


# ------------------------------------------------------------------ M4: connection limits and deadlines


def test_connection_cap_returns_503():
    server = make_server("127.0.0.1", 0, "general-python")
    server._slots = threading.BoundedSemaphore(1)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        slow = socket.create_connection(("127.0.0.1", port), timeout=5)
        slow.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n")  # headers never finished
        time.sleep(0.3)
        second = socket.create_connection(("127.0.0.1", port), timeout=5)
        second.sendall(b"GET /healthz HTTP/1.0\r\n\r\n")
        resp = second.recv(1000)
        assert b"503" in resp.split(b"\r\n")[0]
        slow.close()
        second.close()
    finally:
        stop_server(server, thread)


def test_slow_body_hits_total_read_deadline(monkeypatch):
    monkeypatch.setattr(srv, "READ_DEADLINE_SEC", 2.0)
    server, thread, _ = start_server(rate_limit=1000)
    port = server.server_address[1]
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        s.sendall(b"POST /api/review?lane=general-python HTTP/1.1\r\nHost: x\r\n"
                  b"Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
        start = time.monotonic()
        data = b""
        while True:
            try:
                chunk = s.recv(1000)
            except OSError:
                break
            if not chunk:
                break
            data += chunk
        elapsed = time.monotonic() - start
        s.close()
        assert elapsed < 8, elapsed
    finally:
        stop_server(server, thread)


# ------------------------------------------------------------------ M8: shell env


def test_shell_tool_gets_minimal_env(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "should-not-leak")
    monkeypatch.setenv("GEMINI_API_KEY", "should-not-leak")
    reg = ToolRegistry(WorkspaceSandbox(tmp_path))
    ok, out = reg.execute("run_shell", {"command": "env"})
    assert ok
    assert "should-not-leak" not in out
    assert "PATH=" in out
    assert set(minimal_shell_env()) <= {"PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR"}
    spec = next(s for s in reg.specs() if s.name == "run_shell")
    assert "workspace-jailed" not in spec.description
    assert "not OS-sandboxed" in spec.description


# ------------------------------------------------------------------ headers, exposure, repo hygiene


def test_security_headers_present(client):
    status, body, headers = client.request("/")
    assert status == 200
    lower = {k.lower(): v for k, v in headers.items()}
    assert lower["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in lower["content-security-policy"]
    assert lower["cross-origin-resource-policy"] == "same-origin"


def test_brief_md_removed_from_repo():
    assert not (ROOT / "BRIEF.md").exists()
