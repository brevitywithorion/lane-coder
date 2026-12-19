"""Structural reviewer for the general-python lane (PY001 to PY003)."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path

from lane_coder.lanes.models import Finding, ReviewReport

LANE_NAME = "general-python"
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".tox", "build", "dist"}
TEXT_SUFFIXES = {".py", ".md", ".txt", ".toml", ".cfg", ".ini", ".yaml", ".yml", ".json", ".env", ".sh"}

# Built from pieces so this source file never contains a literal secret-shaped string.
SECRET_PATTERNS = [
    ("OpenAI-style API key", re.compile(r"\b" + "sk" + r"-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("Google API key", re.compile(r"\b" + "AI" + "za" + r"[0-9A-Za-z_\-]{35}")),
    ("GitHub token", re.compile(r"\b" + "gh" + r"[pousr]_[A-Za-z0-9]{30,}")),
    ("AWS access key id", re.compile(r"\b" + "AK" + "IA" + r"[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\b" + "xo" + r"x[abprs]-[A-Za-z0-9\-]{10,}")),
]


def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if path.is_file():
            yield path, rel.as_posix()


def check_syntax(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path, rel in _iter_files(root):
        if path.suffix != ".py":
            continue
        try:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=rel)
        except SyntaxError as exc:
            findings.append(
                Finding(
                    rule_id="PY001",
                    severity="error",
                    file=rel,
                    line=exc.lineno,
                    message=f"Python syntax error: {exc.msg}",
                    fix_hint="Fix the syntax error (missing colon, bracket, or indentation) and re-run the review.",
                )
            )
        except UnicodeDecodeError:
            findings.append(
                Finding(rule_id="PY001", severity="error", file=rel, message="File is not valid UTF-8 text.")
            )
    return findings


def check_secrets(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path, rel in _iter_files(root):
        if path.suffix not in TEXT_SUFFIXES and path.name != ".env":
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            continue
        for idx, line in enumerate(lines, start=1):
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append(
                        Finding(
                            rule_id="PY002",
                            severity="error",
                            file=rel,
                            line=idx,
                            message=f"Possible hardcoded secret ({label}).",
                            fix_hint="Remove the secret and load it from an environment variable.",
                        )
                    )
                    break
    return findings


def _has_tests(root: Path) -> bool:
    if (root / "tests").is_dir() and any((root / "tests").rglob("test_*.py")):
        return True
    for path, _rel in _iter_files(root):
        if path.suffix == ".py" and (path.name.startswith("test_") or path.name.endswith("_test.py")):
            return True
    return False


def check_pytest(root: Path) -> list[Finding]:
    if not _has_tests(root):
        return []
    if os.environ.get("LANE_CODER_SKIP_PROJECT_TESTS") == "1":
        return [Finding(rule_id="PY003", severity="warning", file=".",
                        message="Project tests were not run because test execution is disabled on this server.")]
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return [Finding(rule_id="PY003", severity="error", file=".", message="pytest timed out after 120 seconds.")]
    if proc.returncode == 0:
        return []
    if proc.returncode == 5:
        return []  # no tests collected
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()[-5:]
    if "No module named pytest" in (proc.stderr or ""):
        return [Finding(rule_id="PY003", severity="warning", file=".", message="pytest is not installed; tests were not run.")]
    return [
        Finding(
            rule_id="PY003",
            severity="error",
            file=".",
            message="pytest failed: " + " | ".join(line.strip() for line in tail),
            fix_hint="Fix the failing tests or the code under test, then re-run the review.",
        )
    ]


def review_workspace(workspace: str | Path) -> ReviewReport:
    root = Path(workspace).resolve()
    findings: list[Finding] = []
    findings.extend(check_syntax(root))
    findings.extend(check_secrets(root))
    findings.extend(check_pytest(root))
    passed = not any(f.severity == "error" for f in findings)
    return ReviewReport(
        lane=LANE_NAME,
        workspace=str(root),
        passed=passed,
        findings=findings,
        checks_run=["PY001", "PY002", "PY003"],
    )
