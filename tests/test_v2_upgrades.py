"""Tests for lane-coder v2 upgrades: linters, missing-tool failure, prompt-ready reports, and multi-lane."""

from __future__ import annotations

import importlib.util
import json
import threading
import urllib.request
from pathlib import Path

from lane_coder.cli import main as cli_main
from lane_coder.lanes import LaneLoader, merge_reports
from lane_coder.mcp_server import MCPServer
from lane_coder.server import build_markdown, handle_mcp, make_server

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
LOADER = LaneLoader(ROOT / "lanes")


def _load_wow_checks():
    spec = importlib.util.spec_from_file_location(
        "wow_checks_v2_test", ROOT / "lanes" / "wow-forever-addon" / "checks.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_author_machine_paths_in_repo():
    for rel in ("src", "lanes", "README.md", "Dockerfile"):
        target = ROOT / rel
        paths = [target] if target.is_file() else [p for p in target.rglob("*") if p.is_file()]
        for p in paths:
            if "__pycache__" in p.parts or any(part.endswith(".egg-info") for part in p.parts) or p.suffix in (".pyc", ".pyo"):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            assert "/home/box" not in text, f"Found /home/box in {p}"
            assert "/workspace/addon-fix" not in text, f"Found /workspace/addon-fix in {p}"


def test_no_em_dashes_or_core_gaming_refs():
    for rel in ("src", "lanes", "README.md", "Dockerfile"):
        target = ROOT / rel
        paths = [target] if target.is_file() else [p for p in target.rglob("*") if p.is_file()]
        for p in paths:
            if "__pycache__" in p.parts or any(part.endswith(".egg-info") for part in p.parts) or p.suffix in (".pyc", ".pyo"):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            assert "\u2014" not in text, f"Found em dash in {p}"

    for rel in ("src", "lanes/general-python"):
        for p in (ROOT / rel).rglob("*.py"):
            text = p.read_text(encoding="utf-8", errors="ignore").lower()
            for banned in ("warcraft", "wow-forever", "azeroth", "blizzard"):
                assert banned not in text, f"Found '{banned}' in {p}"


def test_missing_luac_fails_by_default_and_opt_out_warns(tmp_path: Path, monkeypatch):
    wow = _load_wow_checks()
    (tmp_path / "Demo.toc").write_text("## Interface: 16001\n\nCore.lua\n", encoding="utf-8")
    (tmp_path / "Core.lua").write_text("local x = 1\nprint(x)\n", encoding="utf-8")

    monkeypatch.setattr(wow, "find_luac", lambda: None)
    monkeypatch.delenv("LANE_CODER_ALLOW_MISSING_TOOLS", raising=False)

    fail_findings = wow.check_lua_syntax(tmp_path)
    assert len(fail_findings) == 1
    assert fail_findings[0].rule_id == "WOW003"
    assert fail_findings[0].severity == "error"
    assert fail_findings[0].why_it_matters

    monkeypatch.setenv("LANE_CODER_ALLOW_MISSING_TOOLS", "1")
    warn_findings = wow.check_lua_syntax(tmp_path)
    assert len(warn_findings) == 1
    assert warn_findings[0].rule_id == "WOW003"
    assert warn_findings[0].severity == "warning"


def test_luacheck_catches_undefined_global_and_valid_fixture_passes(tmp_path: Path):
    (tmp_path / "Typo.toc").write_text("## Interface: 16001\n\nCore.lua\n", encoding="utf-8")
    (tmp_path / "Core.lua").write_text("local function f()\n  return UnitHelth('player')\nend\nf()\n", encoding="utf-8")

    report = LOADER.get("wow-forever-addon").review_fn(tmp_path)
    assert any(f.rule_id == "WOWP010" and "UnitHelth" in f.message for f in report.findings), report.format_text()
    assert all(f.why_it_matters for f in report.findings)

    valid = LOADER.get("wow-forever-addon").review_fn(FIXTURES / "wow-addon-valid")
    assert valid.passed and valid.findings == []


def test_ruff_catches_undefined_name_and_unused_import(tmp_path: Path):
    (tmp_path / "bad.py").write_text("import os\ndef run():\n    return undeclared_var + 1\n", encoding="utf-8")
    report = LOADER.get("general-python").review_fn(tmp_path)
    assert not report.passed
    assert any(f.rule_id == "PY004" and f.severity == "error" and "undeclared_var" in f.message for f in report.findings)
    assert any(f.rule_id == "PYP001" and f.severity == "warning" and "os" in f.message for f in report.findings)
    assert all(f.why_it_matters for f in report.findings)


def test_build_markdown_prompt_preamble_and_why_it_matters():
    failing = {
        "passed": False,
        "findings": [
            {
                "rule_id": "PY004",
                "severity": "error",
                "file": "app.py",
                "line": 3,
                "message": "ruff F821: Undefined name 'foo'",
                "why_it_matters": "Referencing an undefined name crashes at runtime.",
                "fix_hint": "Define foo before using it.",
            }
        ],
    }
    md_fail = build_markdown("General Python", failing)
    assert "Fix only the Must-Fix issues listed below." in md_fail
    assert "Why this matters: Referencing an undefined name crashes at runtime." in md_fail
    assert "Fix: Define foo before using it." in md_fail

    passing = {"passed": True, "findings": []}
    md_pass = build_markdown("General Python", passing)
    assert "Fix only the Must-Fix issues" not in md_pass
    assert "## Code Checker report: PASS" in md_pass


def test_multi_lane_cli_mcp_and_http(tmp_path: Path, capsys):
    (tmp_path / "Mixed.toc").write_text("## Interface: 16001\n\nCore.lua\n", encoding="utf-8")
    (tmp_path / "Core.lua").write_text("local function f()\n  return UnitHelth('player')\nend\nf()\n", encoding="utf-8")
    (tmp_path / "helper.py").write_text("def g():\n    return missing_py_name\n", encoding="utf-8")

    # CLI multi-lane (--lane a --lane b)
    rc = cli_main(["review", "--lane", "wow-forever-addon", "--lane", "general-python", "--json", str(tmp_path)])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["lanes"] == ["wow-forever-addon", "general-python"]
    assert any(f["rule_id"] == "WOWP010" and f["lane"] == "wow-forever-addon" for f in out["findings"])
    assert any(f["rule_id"] == "PY004" and f["lane"] == "general-python" for f in out["findings"])

    # Stdio MCP multi-lane
    mcp = MCPServer(ROOT / "lanes")
    mcp_res = mcp.call_tool("review_project", {
        "lanes": ["wow-forever-addon", "general-python"],
        "workspace": str(tmp_path),
    })
    assert mcp_res["passed"] is False
    assert mcp_res["lanes"] == ["wow-forever-addon", "general-python"]

    # HTTP API + remote MCP multi-lane
    httpd = make_server("127.0.0.1", 0, default_lane="wow-forever-addon", lanes_dir=ROOT / "lanes")
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        payload = json.dumps({
            "lanes": ["wow-forever-addon", "general-python"],
            "files": [
                {"path": "Mixed.toc", "content": "## Interface: 16001\n\nCore.lua\n"},
                {"path": "Core.lua", "content": "local function f()\n  return UnitHelth('player')\nend\nf()\n"},
                {"path": "helper.py", "content": "def g():\n    return missing_py_name\n"},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/review",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body["passed"] is False
        assert body["lanes"] == ["wow-forever-addon", "general-python"]
        assert any(f["rule_id"] == "WOWP010" for f in body["findings"])
        assert any(f["rule_id"] == "PY004" for f in body["findings"])
        assert "Fix only the Must-Fix issues listed below." in body["markdown_report"]
        assert "Why this matters:" in body["markdown_report"]

        # Remote MCP multi-lane
        rpc = handle_mcp(httpd.service, {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "review_files",
                "arguments": {
                    "lanes": ["wow-forever-addon", "general-python"],
                    "files": [
                        {"path": "Core.lua", "content": "local function f()\n  return UnitHelth('player')\nend\nf()\n"},
                        {"path": "helper.py", "content": "def g():\n    return missing_py_name\n"},
                    ],
                },
            },
        })
        assert rpc is not None and not rpc["result"]["isError"]
        sc = rpc["result"]["structuredContent"]
        assert sc["lanes"] == ["wow-forever-addon", "general-python"]
        assert any(f["rule_id"] == "PY004" for f in sc["findings"])

        # Web UI HTML includes Why this matters and combined option
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as resp:
            html_text = resp.read().decode("utf-8")
        assert "Why this matters: " in html_text
        assert "All checkers (combined)" in html_text
    finally:
        httpd.shutdown()
        httpd.server_close()
