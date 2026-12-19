"""Structural reviewer for the general-python lane (PY001 to PY004, PYP001)."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from lane_coder.lanes.models import Finding, ReviewReport

LANE_NAME = "general-python"
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules", ".tox", "build", "dist"}
TEXT_SUFFIXES = {".py", ".md", ".txt", ".toml", ".cfg", ".ini", ".yaml", ".yml", ".json", ".env", ".sh"}
MAX_LINT_WARNINGS = 40

RULE_WHY: dict[str, str] = {
    "PY001": "Python cannot run a file with a syntax error; the whole module will crash on import.",
    "PY002": "Hardcoded keys or tokens in source files can be leaked if the code is shared or pushed to GitHub.",
    "PY003": "Failing tests mean the code does not match its expected behavior and may break for users.",
    "PY004": "Referencing an undefined variable or broken name causes a NameError crash as soon as that line runs.",
    "PYP001": "Unused imports, unused variables, and similar lint warnings make code harder to maintain and often hide typos.",
}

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
        # Never follow symlinks: a link could point at files outside the reviewed project.
        if path.is_symlink():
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
                    why_it_matters=RULE_WHY["PY001"],
                )
            )
        except (RecursionError, MemoryError):
            # Deeply nested or huge expressions can exhaust the parser instead of raising SyntaxError.
            findings.append(
                Finding(
                    rule_id="PY001",
                    severity="error",
                    file=rel,
                    message="Python syntax error: the file is nested too deeply to parse.",
                    fix_hint="Simplify deeply nested expressions, brackets, or parentheses in this file.",
                    why_it_matters=RULE_WHY["PY001"],
                )
            )
        except UnicodeDecodeError:
            findings.append(
                Finding(
                    rule_id="PY001",
                    severity="error",
                    file=rel,
                    message="File is not valid UTF-8 text.",
                    fix_hint="Re-save the file as UTF-8 text.",
                    why_it_matters=RULE_WHY["PY001"],
                )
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
                            why_it_matters=RULE_WHY["PY002"],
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


def project_tests_enabled() -> bool:
    """Project test suites are untrusted code, so they only run when explicitly opted in.

    LANE_CODER_RUN_PROJECT_TESTS=1 opts in. LANE_CODER_SKIP_PROJECT_TESTS=1 always wins and keeps
    tests disabled, for backwards compatibility.
    """
    if os.environ.get("LANE_CODER_SKIP_PROJECT_TESTS") == "1":
        return False
    return os.environ.get("LANE_CODER_RUN_PROJECT_TESTS") == "1"


def check_pytest(root: Path) -> list[Finding]:
    if not _has_tests(root):
        return []
    if not project_tests_enabled():
        return [
            Finding(
                rule_id="PY003",
                severity="warning",
                file=".",
                message="Project tests were not run because running project test code is disabled by default.",
                fix_hint="Run pytest locally to verify your test suite, or set LANE_CODER_RUN_PROJECT_TESTS=1 to let the checker run it.",
                why_it_matters=RULE_WHY["PY003"],
            )
        ]
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return [
            Finding(
                rule_id="PY003",
                severity="error",
                file=".",
                message="pytest timed out after 120 seconds.",
                fix_hint="Check for infinite loops or slow tests and re-run.",
                why_it_matters=RULE_WHY["PY003"],
            )
        ]
    if proc.returncode == 0:
        return []
    if proc.returncode == 5:
        return []  # no tests collected
    tail = (proc.stdout or proc.stderr or "").strip().splitlines()[-5:]
    if "No module named pytest" in (proc.stderr or ""):
        return [
            Finding(
                rule_id="PY003",
                severity="warning",
                file=".",
                message="pytest is not installed; tests were not run.",
                fix_hint="Install pytest in your Python environment and re-run.",
                why_it_matters=RULE_WHY["PY003"],
            )
        ]
    return [
        Finding(
            rule_id="PY003",
            severity="error",
            file=".",
            message="pytest failed: " + " | ".join(line.strip() for line in tail),
            fix_hint="Fix the failing tests or the code under test, then re-run the review.",
            why_it_matters=RULE_WHY["PY003"],
        )
    ]


def find_ruff() -> str | None:
    env_val = os.environ.get("RUFF")
    if env_val:
        if Path(env_val).is_file():
            return env_val
        resolved = shutil.which(env_val)
        if resolved:
            return resolved
    which_ruff = shutil.which("ruff")
    if which_ruff:
        return which_ruff
    sibling = Path(sys.executable).parent / "ruff"
    if sibling.is_file():
        return str(sibling)
    return None


def _rel_path(root: Path, filename: str) -> str:
    try:
        return Path(filename).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return filename


def _check_with_ruff(ruff: str, root: Path, py_files: list[str]) -> list[Finding]:
    cmd = [
        ruff,
        "check",
        "--output-format",
        "json",
        "--select",
        "E9,F",
        "--no-cache",
        "--isolated",
        # "--" stops ruff from treating a file name such as "--output-file=..." as an option.
        "--",
        *py_files,
    ]
    try:
        proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return [
            Finding(
                rule_id="PYP001",
                severity="warning",
                file=".",
                message="ruff lint check timed out after 30 seconds.",
                fix_hint="Run ruff locally on smaller subsets of files.",
                why_it_matters=RULE_WHY["PYP001"],
            )
        ]
    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return []

    findings: list[Finding] = []
    warnings_added = 0
    truncated_warnings = 0
    for item in items:
        code = item.get("code") or ""
        msg = item.get("message") or "Lint issue"
        loc = item.get("location") or {}
        line = loc.get("row")
        rel = _rel_path(root, str(item.get("filename") or "."))
        # Skip pure syntax errors here because PY001 already reports them with ast.parse.
        if code in ("", "invalid-syntax") or code.startswith("E9"):
            continue
        if code == "F821":
            findings.append(
                Finding(
                    rule_id="PY004",
                    severity="error",
                    file=rel,
                    line=line,
                    message=f"ruff {code}: {msg}",
                    fix_hint="Define or import the missing name, or fix the typo in the variable or function name.",
                    why_it_matters=RULE_WHY["PY004"],
                )
            )
        else:
            if warnings_added < MAX_LINT_WARNINGS:
                warnings_added += 1
                findings.append(
                    Finding(
                        rule_id="PYP001",
                        severity="warning",
                        file=rel,
                        line=line,
                        message=f"ruff {code}: {msg}",
                        fix_hint="Clean up the unused import, variable, or lint warning.",
                        why_it_matters=RULE_WHY["PYP001"],
                    )
                )
            else:
                truncated_warnings += 1
    if truncated_warnings:
        findings.append(
            Finding(
                rule_id="PYP001",
                severity="warning",
                file=".",
                message=f"Plus {truncated_warnings} more ruff lint warning(s) omitted to keep the report readable.",
                fix_hint="Run 'ruff check --select F .' locally to see the full list.",
                why_it_matters=RULE_WHY["PYP001"],
            )
        )
    return findings


def _check_with_pyflakes(pyflakes: str, root: Path, py_files: list[str]) -> list[Finding]:
    try:
        proc = subprocess.run([pyflakes, "--", *py_files], cwd=str(root), capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return []
    findings: list[Finding] = []
    warnings_added = 0
    line_re = re.compile(r"^(.+?):(\d+)(?::\d+)?:\s*(.+)$")
    for raw in (proc.stdout or "").splitlines():
        m = line_re.match(raw.strip())
        if not m:
            continue
        rel = _rel_path(root, m.group(1))
        line_no = int(m.group(2))
        msg = m.group(3).strip()
        if "undefined name" in msg.lower():
            findings.append(
                Finding(
                    rule_id="PY004",
                    severity="error",
                    file=rel,
                    line=line_no,
                    message=f"pyflakes: {msg}",
                    fix_hint="Define or import the missing name, or fix the typo.",
                    why_it_matters=RULE_WHY["PY004"],
                )
            )
        elif warnings_added < MAX_LINT_WARNINGS:
            warnings_added += 1
            findings.append(
                Finding(
                    rule_id="PYP001",
                    severity="warning",
                    file=rel,
                    line=line_no,
                    message=f"pyflakes: {msg}",
                    fix_hint="Clean up the lint warning.",
                    why_it_matters=RULE_WHY["PYP001"],
                )
            )
    return findings


def check_lint(root: Path) -> list[Finding]:
    py_files = [rel for path, rel in _iter_files(root) if path.suffix == ".py"]
    if not py_files:
        return []
    ruff = find_ruff()
    if ruff:
        return _check_with_ruff(ruff, root, py_files)
    pyflakes = shutil.which("pyflakes")
    if pyflakes:
        return _check_with_pyflakes(pyflakes, root, py_files)
    return [
        Finding(
            rule_id="PYP001",
            severity="warning",
            file=".",
            message="ruff is not installed; Python undefined-name and lint checks were skipped.",
            fix_hint="Install ruff ('pip install ruff') to enable undefined-name and unused-import checks.",
            why_it_matters=RULE_WHY["PYP001"],
        )
    ]


def review_workspace(workspace: str | Path) -> ReviewReport:
    root = Path(workspace).resolve()
    findings: list[Finding] = []
    findings.extend(check_syntax(root))
    findings.extend(check_secrets(root))
    findings.extend(check_lint(root))
    findings.extend(check_pytest(root))
    passed = not any(f.severity == "error" for f in findings)
    return ReviewReport(
        lane=LANE_NAME,
        workspace=str(root),
        passed=passed,
        findings=findings,
        checks_run=["PY001", "PY002", "PY003", "PY004", "PYP001"],
    )
