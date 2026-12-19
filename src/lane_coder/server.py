"""Hosted HTTP review server: web checker, JSON API, and remote MCP endpoint.

Pure Python standard library (plus the lanes' own dependencies). The server is
domain neutral: every title, description, and rule comes from the loaded lane
metadata, and the default lane is chosen with --default-lane or the
LANE_CODER_DEFAULT_LANE environment variable.

Endpoints:
  GET  /             single-page web checker
  GET  /healthz      liveness and lane list
  GET  /api/lanes    available lanes
  POST /api/review   review a zip upload, inline files, or a public GitHub repo
  POST /mcp          Streamable HTTP MCP (JSON-RPC 2.0)
"""

from __future__ import annotations

import html
import io
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urlsplit

from lane_coder import __version__
from lane_coder.lanes import LaneLoader, parse_lane_names

MB = 1024 * 1024
MAX_ZIP_COMPRESSED = 15 * MB
MAX_ZIP_UNCOMPRESSED = 25 * MB
MAX_FILES = 500
MAX_INLINE_TOTAL = 10 * MB
MAX_CLONE_FILES = 5000
MAX_CLONE_SIZE = 150 * MB
MAX_JSON_BODY = 12 * MB
CLONE_TIMEOUT_SEC = 20
REVIEW_LOCK_TIMEOUT_SEC = 60
MAX_ZIP_ENTRIES = 1000
MAX_MCP_BATCH = 5
MAX_TRACKED_CLIENTS = 5000
MAX_CONCURRENT_CONNECTIONS = 32
READ_DEADLINE_SEC = 30.0
CLONE_BLOB_LIMIT = "15m"

GITHUB_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
DRIVE_RE = re.compile(r"^[A-Za-z]:")
LANE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

MCP_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18"}
MCP_DEFAULT_PROTOCOL = "2025-03-26"

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Accept, Authorization, Mcp-Session-Id, MCP-Protocol-Version",
    "Access-Control-Expose-Headers": "Mcp-Session-Id",
    "Access-Control-Max-Age": "86400",
}


class ReviewError(Exception):
    """A client-facing error with an HTTP status code."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------- lanes


def resolve_default_lane(loader: LaneLoader, requested: str | None) -> str:
    names = [lane.name for lane in loader.list_lanes()]
    if requested:
        if requested not in names:
            raise ValueError(f"Unknown default lane '{requested}'. Available lanes: {', '.join(names) or 'none'}")
        return requested
    if "general-python" in names:
        return "general-python"
    if names:
        return names[0]
    raise ValueError(f"No lanes found in {loader.lanes_dir}")


# --------------------------------------------------------------------------- guardrails


def safe_relative_path(raw: Any) -> str:
    """Validate an untrusted relative path and return it normalized with forward slashes."""
    if not isinstance(raw, str) or not raw.strip():
        raise ReviewError(400, "Every file needs a non-empty path.")
    if "\x00" in raw:
        raise ReviewError(400, "Unsafe path rejected (contains a null byte).")
    path = raw.replace("\\", "/")
    if path.startswith("/") or DRIVE_RE.match(path):
        raise ReviewError(400, f"Absolute path rejected: {raw}")
    parts = [p for p in PurePosixPath(path).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ReviewError(400, f"Unsafe path rejected: {raw}")
    if any(DRIVE_RE.match(p) for p in parts):
        raise ReviewError(400, f"Unsafe path rejected: {raw}")
    return "/".join(parts)


def _dir_stats(root: Path) -> tuple[int, int]:
    files = 0
    size = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            p = Path(dirpath) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                files += 1
                size += st.st_size
    return files, size


def _remove_symlinks(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for name in list(dirnames) + filenames:
            p = Path(dirpath) / name
            if p.is_symlink():
                try:
                    if name in dirnames:
                        dirnames.remove(name)
                    p.unlink()
                except OSError:
                    pass


def extract_zip(data: bytes, dest: Path) -> None:
    if len(data) > MAX_ZIP_COMPRESSED:
        raise ReviewError(413, "The zip file is larger than 15 MB. Please upload a smaller project.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError):
        raise ReviewError(400, "That file is not a valid zip archive.") from None
    with zf:
        if len(zf.infolist()) > MAX_ZIP_ENTRIES:
            raise ReviewError(413, f"The zip file has more than {MAX_ZIP_ENTRIES} entries.")
        members: list[tuple[zipfile.ZipInfo, str]] = []
        seen: set[str] = set()
        total = 0
        for info in zf.infolist():
            name = info.filename
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ReviewError(400, f"Symlinks are not allowed in zip files: {name}")
            if name.endswith("/"):
                if name.strip("/"):
                    safe_relative_path(name)
                continue
            rel = safe_relative_path(name)
            if info.flag_bits & 0x1:
                raise ReviewError(400, "Password-protected zip files are not supported.")
            if rel in seen:
                raise ReviewError(400, f"Duplicate path in zip file: {rel}")
            seen.add(rel)
            total += info.file_size
            members.append((info, rel))
        if not members:
            raise ReviewError(400, "The zip file does not contain any files.")
        if len(members) > MAX_FILES:
            raise ReviewError(413, f"The zip file has more than {MAX_FILES} files.")
        if total > MAX_ZIP_UNCOMPRESSED:
            raise ReviewError(413, "The zip file expands to more than 25 MB.")
        written = 0
        for info, rel in members:
            target = dest / rel
            if target.exists() and target.is_dir():
                raise ReviewError(400, f"Conflicting paths in zip file: {rel}")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as out:
                    while True:
                        chunk = src.read(64 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_ZIP_UNCOMPRESSED:
                            raise ReviewError(413, "The zip file expands to more than 25 MB.")
                        out.write(chunk)
            except ReviewError:
                raise
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as exc:
                raise ReviewError(400, f"Could not read a file inside the zip archive ({rel}).") from None


def write_inline_files(files: Any, dest: Path) -> None:
    if not isinstance(files, list) or not files:
        raise ReviewError(400, "Send a non-empty 'files' list of {path, content} objects.")
    if len(files) > MAX_FILES:
        raise ReviewError(413, f"Too many files (limit {MAX_FILES}).")
    total = 0
    prepared: list[tuple[str, str]] = []
    for item in files:
        if not isinstance(item, dict):
            raise ReviewError(400, "Each entry in 'files' must be an object with 'path' and 'content'.")
        rel = safe_relative_path(item.get("path"))
        content = item.get("content", "")
        if not isinstance(content, str):
            raise ReviewError(400, f"File content must be text: {rel}")
        total += len(content.encode("utf-8", "surrogateescape"))
        if total > MAX_INLINE_TOTAL:
            raise ReviewError(413, "The uploaded files are larger than 10 MB in total.")
        prepared.append((rel, content))
    for rel, content in prepared:
        target = dest / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", errors="surrogateescape")
        except (OSError, ValueError) as exc:
            raise ReviewError(400, f"Could not store file {rel}: {exc.strerror if isinstance(exc, OSError) else exc}") from None


def validate_github_url(url: Any) -> str:
    if not isinstance(url, str) or not GITHUB_URL_RE.match(url.strip()):
        raise ReviewError(400, "Only public GitHub links like https://github.com/owner/repo are accepted.")
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    return cleaned


def validate_branch(branch: Any) -> str | None:
    if branch in (None, ""):
        return None
    if (not isinstance(branch, str) or not BRANCH_RE.match(branch) or ".." in branch
            or "//" in branch or branch.endswith(".lock") or branch.endswith("/")):
        raise ReviewError(400, "That branch name is not valid.")
    return branch


def _kill_process_group(proc: subprocess.Popen) -> None:
    """Kill a child and every descendant it started (git helpers, linters, luac workers)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def run_killable(cmd: list[str], *, timeout: float, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Run a command in its own session; on timeout kill the whole process group, not just the parent."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            env=env, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_process_group(proc)
        try:
            proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError, OSError):
            pass
        raise
    except BaseException:
        _kill_process_group(proc)
        raise
    return proc.returncode, out or "", err or ""


def clone_github(url: str, branch: str | None, dest: Path) -> None:
    # --filter skips blobs larger than the limit, so one huge file cannot fill the disk.
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never", "clone",
           "--depth", "1", "--no-recurse-submodules", "--single-branch", "--quiet",
           f"--filter=blob:limit={CLONE_BLOB_LIMIT}"]
    if branch:
        cmd += ["--branch", branch]
    cmd += ["--", url, str(dest)]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(dest.parent),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ALLOW_PROTOCOL": "https",
        "LC_ALL": "C",
    }
    try:
        returncode, _out, _err = run_killable(cmd, timeout=CLONE_TIMEOUT_SEC, env=env)
    except subprocess.TimeoutExpired:
        raise ReviewError(504, "Cloning the GitHub repository took too long (20 second limit).") from None
    except FileNotFoundError:
        raise ReviewError(500, "git is not installed on this server.") from None
    if returncode != 0:
        raise ReviewError(400, "Could not clone that repository. Check that it is public and the branch exists.")
    _remove_symlinks(dest)
    shutil.rmtree(dest / ".git", ignore_errors=True)
    files, size = _dir_stats(dest)
    if files > MAX_CLONE_FILES or size > MAX_CLONE_SIZE:
        raise ReviewError(413, "That repository is too large to check here.")


class RateLimiter:
    """Thread-safe per-client sliding window limiter."""

    def __init__(self, limit: int = 20, window_sec: float = 60.0, max_keys: int = MAX_TRACKED_CLIENTS) -> None:
        self.limit = limit
        self.window_sec = window_sec
        self.max_keys = max(1, max_keys)
        # Ordered by last use, so the oldest client can be evicted when the hard cap is reached.
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str, cost: int = 1) -> bool:
        if self.limit <= 0:
            return True
        cost = max(1, int(cost))
        now = time.monotonic()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = deque()
                self._hits[key] = hits
            self._hits.move_to_end(key)
            while hits and now - hits[0] > self.window_sec:
                hits.popleft()
            allowed = len(hits) + cost <= self.limit
            if allowed:
                hits.extend([now] * cost)
            while len(self._hits) > self.max_keys:
                self._hits.popitem(last=False)
            return allowed

    def tracked_clients(self) -> int:
        with self._lock:
            return len(self._hits)


# --------------------------------------------------------------------------- review


def build_markdown(lane_title: str, report: dict[str, Any]) -> str:
    status = "PASS" if report["passed"] else "NEEDS FIXES"

    def plural(n: int, word: str) -> str:
        return f"{n} {word}{'' if n == 1 else 's'}"

    errors = [f for f in report["findings"] if f.get("severity") == "error"]
    warnings = [f for f in report["findings"] if f.get("severity") != "error"]
    multi_lane = len(report.get("lanes") or []) > 1
    lines: list[str] = []
    if not report["passed"]:
        lines.extend([
            "Fix only the Must-Fix issues listed below. Return complete updated files for each file you change, and do not modify unrelated code or behavior.",
            "",
        ])
    lines.extend([
        f"## Code Checker report: {status}",
        f"Checker: {lane_title}",
        f"Result: {plural(len(errors), 'must-fix issue')}, {plural(len(warnings), 'optional tip')}",
    ])

    def section(title: str, items: list[dict[str, Any]]) -> None:
        lines.append("")
        lines.append(f"### {title}")
        if not items:
            lines.append("None.")
            return
        for f in items:
            loc = f.get("file") or "."
            if f.get("line"):
                loc = f"{loc}:{f['line']}"
            lane_tag = f"[{f['lane']}] " if multi_lane and f.get("lane") else ""
            lines.append(f"- {lane_tag}**{f.get('rule_id', '')}** {loc}: {f.get('message', '')}")
            if f.get("why_it_matters"):
                lines.append(f"  - Why this matters: {f['why_it_matters']}")
            if f.get("fix_hint"):
                lines.append(f"  - Fix: {f['fix_hint']}")

    section(f"Must Fix (Hard Rules): {len(errors)}", errors)
    section(f"Good Practice Tips (Optional): {len(warnings)}", warnings)
    return "\n".join(lines) + "\n"


class ReviewService:
    def __init__(self, lanes_dir: str | Path | None = None, default_lane: str | None = None) -> None:
        self.loader = LaneLoader(lanes_dir)
        self.default_lane = resolve_default_lane(self.loader, default_lane)
        self._review_lock = threading.Lock()
        self.review_timeout = float(_env_int("LANE_CODER_REVIEW_TIMEOUT", 60))

    def lanes(self) -> list[dict[str, Any]]:
        out = []
        for lane in self.loader.list_lanes():
            info = lane.summary()
            info["rule_summary"] = lane.rules_markdown
            out.append(info)
        return out

    def get_lane(self, name: Any):
        chosen = name or self.default_lane
        if not isinstance(chosen, str) or not LANE_NAME_RE.match(chosen):
            raise ReviewError(400, "Unknown checker.")
        try:
            lane = self.loader.get(chosen)
        except KeyError:
            raise ReviewError(400, f"Unknown checker '{chosen}'.") from None
        if lane.review_fn is None:
            raise ReviewError(400, f"Checker '{chosen}' cannot review projects.")
        return lane

    def get_lanes(self, lane: Any = None, lanes: Any = None) -> list[Any]:
        raw = lanes if lanes is not None else lane
        try:
            names = parse_lane_names(raw, default=self.default_lane)
        except ValueError:
            raise ReviewError(400, "Unknown checker.") from None
        if not names:
            names = [self.default_lane]
        if names == ["all"]:
            all_reviewable = [item for item in self.loader.list_lanes() if item.review_fn is not None]
            if not all_reviewable:
                raise ReviewError(400, "No checkers available.")
            return all_reviewable
        return [self.get_lane(name) for name in names]

    def _run_review(self, lane_specs: list[Any], root: Path) -> dict[str, Any]:
        # Reviews run in a child process with a time limit. The child never executes uploaded
        # project code (for example test suites): LANE_CODER_SKIP_PROJECT_TESTS is set for it.
        if not self._review_lock.acquire(timeout=REVIEW_LOCK_TIMEOUT_SEC):
            raise ReviewError(503, "The checker is busy. Please try again in a moment.")
        lane_names = [spec.name for spec in lane_specs]
        try:
            data = run_review_subprocess(self.loader.lanes_dir, lane_names, root, self.review_timeout)
        finally:
            self._review_lock.release()
        data.pop("workspace", None)
        findings = []
        prefix = str(root.resolve()) + "/"
        for f in data.get("findings", []):
            item = dict(f)
            if isinstance(item.get("file"), str):
                item["file"] = item["file"].replace(prefix, "")
            findings.append(item)
        findings.sort(key=lambda f: (f.get("severity") != "error", str(f.get("file")), f.get("line") or 0))
        combined_title = " + ".join(spec.title for spec in lane_specs)
        result = {
            "passed": bool(data.get("passed")),
            "lane": ",".join(lane_names),
            "lanes": lane_names,
            "lane_title": combined_title,
            "error_count": int(data.get("error_count", 0)),
            "warning_count": int(data.get("warning_count", 0)),
            "checks_run": data.get("checks_run", []),
            "findings": findings,
        }
        result["markdown_report"] = build_markdown(combined_title, result)
        return result

    def review(self, *, lane: Any = None, lanes: Any = None, zip_bytes: bytes | None = None,
               files: Any = None, github_url: Any = None, branch: Any = None) -> dict[str, Any]:
        lane_specs = self.get_lanes(lane=lane, lanes=lanes)
        tmp = tempfile.TemporaryDirectory(prefix="lane-coder-review-")
        try:
            root = Path(tmp.name) / "project"
            root.mkdir()
            if zip_bytes is not None:
                extract_zip(zip_bytes, root)
                source = "zip"
            elif github_url is not None:
                url = validate_github_url(github_url)
                clone_github(url, validate_branch(branch), root)
                source = "github"
            elif files is not None:
                write_inline_files(files, root)
                source = "files"
            else:
                raise ReviewError(400, "Send a zip file, a 'files' list, or a 'github_url'.")
            result = self._run_review(lane_specs, root)
            result["source"] = source
            return result
        finally:
            tmp.cleanup()


REVIEW_WORKER = r"""
import json, sys
from pathlib import Path
from lane_coder.lanes import LaneLoader, merge_reports
loader = LaneLoader(sys.argv[1])
lane_names = json.loads(sys.argv[2])
root = Path(sys.argv[3])
reports = [loader.get(name).review_fn(root) for name in lane_names]
sys.stdout.write(json.dumps(merge_reports(reports).to_dict()))
"""


def run_review_subprocess(lanes_dir: Path, lane_name: str | list[str], root: Path, timeout: float) -> dict[str, Any]:
    """Run one or more lane reviewers in a child process so a slow or runaway review can be stopped."""
    lane_names = [lane_name] if isinstance(lane_name, str) else list(lane_name)
    env = dict(os.environ)
    env["LANE_CODER_SKIP_PROJECT_TESTS"] = "1"
    src_dir = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        returncode, stdout, stderr = run_killable(
            [sys.executable, "-c", REVIEW_WORKER, str(lanes_dir), json.dumps(lane_names), str(root)],
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired:
        raise ReviewError(504, f"The check took longer than {int(timeout)} seconds and was stopped. "
                               "Try a smaller project, for example just one folder.") from None
    if returncode != 0:
        # Keep diagnostics server-side only; callers never see stderr or temp paths.
        sys.stderr.write(f"lane-coder review worker exited with code {returncode}:\n{stderr}\n")
        sys.stderr.flush()
        raise ReviewError(500, "The checker could not complete this review.")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        sys.stderr.write("lane-coder review worker returned invalid JSON\n")
        raise ReviewError(500, "The checker could not complete this review.") from None


# --------------------------------------------------------------------------- MCP


REMOTE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_lanes",
        "description": "List the available checker lanes with their summaries.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "inspect_lane",
        "description": "Return a lane's metadata, system prompt, and rules.",
        "inputSchema": {
            "type": "object",
            "properties": {"lane": {"type": "string", "description": "Lane name. Defaults to the server default."}},
        },
    },
    {
        "name": "review_files",
        "description": (
            "Review a project against a lane's rules. Send the files inline as a list of "
            "{path, content} objects, or send a public GitHub repository URL. Returns pass/fail, "
            "findings with rule IDs, files, and lines, and a ready-to-paste Markdown report."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "lane": {"type": "string", "description": "Lane name, or comma-separated lane names. Defaults to the server default."},
                "lanes": {"type": "array", "items": {"type": "string"}, "description": "Optional list of lane names to run together and merge."},
                "files": {
                    "type": "array",
                    "description": "Project files with relative paths and text content.",
                    "items": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                        "required": ["path", "content"],
                    },
                },
                "github_url": {"type": "string", "description": "Public https://github.com/owner/repo URL."},
                "branch": {"type": "string", "description": "Optional branch for github_url."},
            },
        },
    },
]


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_mcp(service: ReviewService, request: Any) -> dict[str, Any] | None:
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return _rpc_error(request.get("id") if isinstance(request, dict) else None, -32600, "Invalid request")
    method = request["method"]
    req_id = request.get("id")
    params = request.get("params") or {}
    if not isinstance(params, dict):
        return _rpc_error(req_id, -32602, "Invalid params")
    if method.startswith("notifications/") or "id" not in request:
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in MCP_PROTOCOLS else MCP_DEFAULT_PROTOCOL
        result: Any = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "lane-coder", "version": __version__},
            "instructions": "Call list_lanes to see checkers, then review_files with inline files or a public GitHub URL.",
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": REMOTE_TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _rpc_error(req_id, -32602, "Tool arguments must be an object")
        try:
            payload = _call_remote_tool(service, name, args)
            result = {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                      "structuredContent": payload, "isError": False}
        except ReviewError as exc:
            if exc.status == 404:
                return _rpc_error(req_id, -32602, exc.message)
            result = {"content": [{"type": "text", "text": exc.message}], "isError": True}
    else:
        return _rpc_error(req_id, -32601, f"Method not found: {method}")
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _call_remote_tool(service: ReviewService, name: Any, args: dict[str, Any]) -> Any:
    if name == "list_lanes":
        return {"default_lane": service.default_lane,
                "lanes": [lane.summary() for lane in service.loader.list_lanes()]}
    if name == "inspect_lane":
        lane_name = args.get("lane") or service.default_lane
        if not isinstance(lane_name, str) or not LANE_NAME_RE.match(lane_name):
            raise ReviewError(400, "Unknown lane.")
        try:
            lane = service.loader.get(lane_name)
        except KeyError:
            raise ReviewError(400, f"Unknown lane '{lane_name}'.") from None
        info = lane.summary()
        info.update({"system_prompt": lane.system_prompt, "rules": lane.rules_markdown})
        return info
    if name == "review_files":
        files = args.get("files")
        github_url = args.get("github_url")
        if files is None and github_url is None:
            raise ReviewError(400, "Provide 'files' or 'github_url'.")
        if files is not None and github_url is not None:
            raise ReviewError(400, "Provide either 'files' or 'github_url', not both.")
        return service.review(lane=args.get("lane"), lanes=args.get("lanes"), files=files, github_url=github_url, branch=args.get("branch"))
    raise ReviewError(404, f"Unknown tool: {name}")



# --------------------------------------------------------------------------- HTTP

INDEX_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
  :root { --bg:#f5f7fb; --card:#fff; --ink:#1c2333; --muted:#5b6478; --line:#e2e6ef;
          --brand:#3b5bdb; --brand-ink:#fff; --ok:#1f8a4c; --ok-bg:#e6f6ec;
          --bad:#b45309; --bad-bg:#fff4e0; --err:#b42318; --tip:#1d4ed8; --tip-bg:#eaf0ff; }
  * { box-sizing: border-box; }
  body { margin:0; font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--ink); }
  main { max-width: 860px; margin: 0 auto; padding: 32px 18px 48px; }
  header { text-align:center; margin-bottom: 22px; }
  h1 { font-size: 2.1rem; margin: 0 0 6px; }
  .subtitle { color: var(--muted); margin: 0 auto; max-width: 640px; }
  .lane-pick { margin-top: 12px; font-size: .9rem; color: var(--muted); }
  .card { background: var(--card); border:1px solid var(--line); border-radius: 16px; padding: 20px; box-shadow: 0 2px 10px rgba(20,30,60,.05); }
  .tabs { display:flex; gap:8px; flex-wrap:wrap; margin-bottom: 16px; }
  .tab { border:1px solid var(--line); background:#f0f2f8; color:var(--ink); padding:9px 14px; border-radius: 999px; cursor:pointer; font-size: .95rem; }
  .tab[aria-selected="true"] { background: var(--brand); border-color: var(--brand); color: var(--brand-ink); }
  .panel[hidden] { display:none; }
  .drop { border: 2px dashed #b7c0d6; border-radius: 14px; padding: 34px 16px; text-align:center; background:#fafbfe; transition: background .15s, border-color .15s; }
  .drop.over { background:#eaf0ff; border-color: var(--brand); }
  .drop p { margin: 0 0 14px; color: var(--muted); }
  .drop .big { font-size: 1.15rem; color: var(--ink); font-weight: 600; }
  .btn { border:1px solid var(--line); background:#fff; padding:10px 16px; border-radius: 10px; cursor:pointer; font-size: .95rem; }
  .btn:hover { border-color: var(--brand); }
  .picked { margin-top: 12px; text-align:center; color: var(--muted); min-height: 1.4em; }
  label { display:block; font-weight:600; margin: 10px 0 6px; }
  input[type=text], textarea, select { width:100%; padding: 11px 12px; border:1px solid var(--line); border-radius: 10px; font: inherit; background:#fff; }
  textarea { min-height: 220px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .92rem; }
  .hint { color: var(--muted); font-size: .88rem; margin-top: 6px; }
  .primary { display:block; width:100%; margin-top: 18px; padding: 15px; font-size: 1.15rem; font-weight: 700; border:0; border-radius: 12px; background: var(--brand); color: var(--brand-ink); cursor:pointer; }
  .primary:disabled { opacity:.6; cursor: progress; }
  .loading { display:none; align-items:center; justify-content:center; gap:10px; margin-top: 14px; color: var(--muted); }
  .loading.on { display:flex; }
  .spinner { width:20px; height:20px; border:3px solid #cfd6ea; border-top-color: var(--brand); border-radius:50%; animation: spin .8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .error-box { display:none; margin-top: 14px; padding: 12px 14px; border-radius: 10px; background:#fdecea; color: var(--err); }
  .error-box.on { display:block; }
  #report { margin-top: 22px; }
  .banner { border-radius: 14px; padding: 20px; text-align:center; }
  .banner.pass { background: var(--ok-bg); color: var(--ok); }
  .banner.fail { background: var(--bad-bg); color: var(--bad); }
  .banner .status { font-size: 2rem; font-weight: 800; letter-spacing: .02em; }
  .banner .counts { font-size: 1rem; }
  .actions { display:flex; justify-content:center; margin: 14px 0 6px; }
  h2 { font-size: 1.15rem; margin: 22px 0 10px; }
  .finding { border:1px solid var(--line); border-left: 5px solid var(--err); border-radius: 10px; padding: 12px 14px; margin-bottom: 10px; background:#fff; }
  .finding.warning { border-left-color: var(--tip); }
  .finding .top { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom: 4px; }
  .pill { font-size:.78rem; font-weight:700; padding: 2px 9px; border-radius: 999px; background:#fdecea; color: var(--err); }
  .finding.warning .pill { background: var(--tip-bg); color: var(--tip); }
  .loc { font-family: ui-monospace, Menlo, Consolas, monospace; font-size:.88rem; color: var(--muted); }
  .why { margin-top: 5px; font-size: .91rem; color: #3d4860; }
  .why b { color: #2a3447; }
  .fix { margin-top: 5px; font-size: .93rem; }
  .fix b { color: var(--ok); }
  .lane-badge { font-size: .74rem; padding: 2px 7px; border-radius: 999px; background: #eef1f7; color: #475467; }
  .none { color: var(--muted); }
  footer { margin-top: 30px; color: var(--muted); font-size: .88rem; }
  footer code { background:#eef1f7; padding: 1px 6px; border-radius: 6px; }
  .sr { position:absolute; width:1px; height:1px; overflow:hidden; clip: rect(0 0 0 0); }
</style>
</head>
<body>
<main>
  <header>
    <h1 id="title">Code Checker</h1>
    <p class="subtitle" id="subtitle"></p>
    <div class="lane-pick" id="lane-pick" hidden>
      <label for="lane-select" style="display:inline;font-weight:500">Checker: </label>
      <select id="lane-select" style="width:auto;display:inline-block;padding:6px 8px"></select>
    </div>
  </header>

  <section class="card">
    <div class="tabs" role="tablist">
      <button class="tab" role="tab" data-tab="drop" aria-selected="true">Drop Folder or Zip</button>
      <button class="tab" role="tab" data-tab="github" aria-selected="false">GitHub Link</button>
      <button class="tab" role="tab" data-tab="paste" aria-selected="false">Paste Code</button>
    </div>

    <div class="panel" id="panel-drop" role="tabpanel">
      <div class="drop" id="drop">
        <p class="big">Drag your project folder or .zip file here</p>
        <p>or choose one:</p>
        <button class="btn" type="button" id="choose-folder">Choose Folder</button>
        <button class="btn" type="button" id="choose-zip">Choose .zip</button>
        <input class="sr" type="file" id="folder-input" webkitdirectory multiple>
        <input class="sr" type="file" id="zip-input" accept=".zip,application/zip">
      </div>
      <div class="picked" id="picked">Nothing selected yet.</div>
    </div>

    <div class="panel" id="panel-github" role="tabpanel" hidden>
      <label for="gh-url">Public GitHub link</label>
      <input type="text" id="gh-url" placeholder="https://github.com/owner/repo" autocomplete="off" spellcheck="false">
      <label for="gh-branch">Branch (optional)</label>
      <input type="text" id="gh-branch" placeholder="Leave blank for the default branch" autocomplete="off" spellcheck="false">
      <p class="hint">The repository must be public.</p>
    </div>

    <div class="panel" id="panel-paste" role="tabpanel" hidden>
      <label for="paste-name">File name</label>
      <input type="text" id="paste-name" value="__PASTE_DEFAULT__" autocomplete="off" spellcheck="false">
      <label for="paste-code">Your code</label>
      <textarea id="paste-code" spellcheck="false" placeholder="Paste your code here"></textarea>
    </div>

    <button class="primary" id="check" type="button">Check My Project</button>
    <div class="loading" id="loading"><div class="spinner"></div><span>Checking your project...</span></div>
    <div class="error-box" id="error"></div>
  </section>

  <section id="report" hidden></section>

  <footer>
    <details>
      <summary>For developers and AI agents</summary>
      <p>HTTP API: <code>POST <span class="origin"></span>/api/review</code> with a zip body (<code>Content-Type: application/zip</code>) or JSON <code>{"files": [{"path": "...", "content": "..."}]}</code> or <code>{"github_url": "https://github.com/owner/repo"}</code>. Add <code>?lane=NAME</code> (or <code>?lane=a,b</code> / JSON <code>"lanes": ["a", "b"]</code>) to pick one or more checkers.</p>
      <p>Remote MCP (Streamable HTTP): <code>POST <span class="origin"></span>/mcp</code> with tools <code>list_lanes</code>, <code>inspect_lane</code>, and <code>review_files</code>.</p>
      <p>Available checkers: <a href="/api/lanes">/api/lanes</a></p>
    </details>
  </footer>
</main>

<script id="lane-data" type="application/json">__LANE_DATA__</script>
<script>
(function () {
  var data = JSON.parse(document.getElementById("lane-data").textContent);
  var lane = data.active;
  var lanes = data.lanes;
  var state = { tab: "drop", zip: null, files: null };
  var $ = function (id) { return document.getElementById(id); };

  var allNames = lanes.map(function (l) { return l.name; }).join(",");
  function activeLane() {
    if (lane && lane.indexOf(",") !== -1) {
      return { title: "Combined Checkers", description: "Runs all selected checkers together and merges the report card." };
    }
    for (var i = 0; i < lanes.length; i++) { if (lanes[i].name === lane) return lanes[i]; }
    return lanes[0] || { title: "", description: "" };
  }
  function showLane() {
    var l = activeLane();
    $("subtitle").textContent = (l.title ? l.title + ": " : "") + (l.description || "Drop your project and get a plain-English report card.");
    document.title = "Code Checker" + (l.title ? " - " + l.title : "");
  }
  if (lanes.length > 1) {
    var sel = $("lane-select");
    lanes.forEach(function (l) {
      var o = document.createElement("option");
      o.value = l.name; o.textContent = l.title || l.name;
      if (l.name === lane) o.selected = true;
      sel.appendChild(o);
    });
    var allOpt = document.createElement("option");
    allOpt.value = allNames;
    allOpt.textContent = "All checkers (combined)";
    if (lane === allNames || lane === "all") allOpt.selected = true;
    sel.appendChild(allOpt);
    if (lane && lane.indexOf(",") !== -1 && lane !== allNames) {
      var customOpt = document.createElement("option");
      customOpt.value = lane;
      customOpt.textContent = "Custom: " + lane;
      customOpt.selected = true;
      sel.appendChild(customOpt);
    }
    sel.addEventListener("change", function () { lane = sel.value; showLane(); });
    $("lane-pick").hidden = false;
  }
  showLane();
  document.querySelectorAll(".origin").forEach(function (el) { el.textContent = location.origin; });

  document.querySelectorAll(".tab").forEach(function (t) {
    t.addEventListener("click", function () {
      state.tab = t.dataset.tab;
      document.querySelectorAll(".tab").forEach(function (x) { x.setAttribute("aria-selected", x === t ? "true" : "false"); });
      ["drop", "github", "paste"].forEach(function (n) { $("panel-" + n).hidden = n !== state.tab; });
      hideError();
    });
  });

  var MAX_FILE = 2 * 1024 * 1024;
  function looksBinary(buf) {
    var a = new Uint8Array(buf), n = Math.min(a.length, 8000);
    for (var i = 0; i < n; i++) { if (a[i] === 0) return true; }
    return false;
  }
  async function readEntries(list) {
    var out = [], skipped = 0;
    for (var i = 0; i < list.length; i++) {
      var f = list[i];
      var path = f.relativePath || f.webkitRelativePath || f.name;
      if (/(^|\/)(\.git|node_modules)(\/|$)/.test(path)) { skipped++; continue; }
      if (f.size > MAX_FILE) { skipped++; continue; }
      var buf = await f.arrayBuffer();
      if (looksBinary(buf)) { skipped++; continue; }
      out.push({ path: path, content: new TextDecoder("utf-8").decode(buf) });
    }
    return { files: out, skipped: skipped };
  }
  function setPicked(text) { $("picked").textContent = text; }

  async function useFileList(fileList) {
    var arr = Array.prototype.slice.call(fileList);
    if (arr.length === 1 && /\.zip$/i.test(arr[0].name) && !arr[0].webkitRelativePath && !arr[0].relativePath) {
      state.zip = arr[0]; state.files = null;
      setPicked("Selected zip: " + arr[0].name);
      return;
    }
    var r = await readEntries(arr);
    state.files = r.files; state.zip = null;
    setPicked("Selected " + r.files.length + " text file(s)" + (r.skipped ? " (" + r.skipped + " skipped as binary, large, or ignored)" : "") + ".");
  }

  $("choose-folder").addEventListener("click", function () { $("folder-input").click(); });
  $("choose-zip").addEventListener("click", function () { $("zip-input").click(); });
  $("folder-input").addEventListener("change", function (e) { useFileList(e.target.files); });
  $("zip-input").addEventListener("change", function (e) {
    if (e.target.files[0]) { state.zip = e.target.files[0]; state.files = null; setPicked("Selected zip: " + e.target.files[0].name); }
  });

  function readAllEntries(reader) {
    return new Promise(function (resolve) {
      var all = [];
      (function next() {
        reader.readEntries(function (batch) {
          if (!batch.length) return resolve(all);
          all = all.concat(batch); next();
        }, function () { resolve(all); });
      })();
    });
  }
  async function walkEntry(entry, prefix, out) {
    if (entry.isFile) {
      var file = await new Promise(function (res, rej) { entry.file(res, rej); });
      file.relativePath = prefix + entry.name;
      out.push(file);
    } else if (entry.isDirectory) {
      var children = await readAllEntries(entry.createReader());
      for (var i = 0; i < children.length; i++) { await walkEntry(children[i], prefix + entry.name + "/", out); }
    }
  }
  // Keep a file dropped anywhere outside the dashed box from navigating the browser away.
  ["dragover", "drop"].forEach(function (ev) {
    window.addEventListener(ev, function (e) { e.preventDefault(); });
  });

  var drop = $("drop");
  ["dragenter", "dragover"].forEach(function (ev) { drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add("over"); }); });
  ["dragleave", "drop"].forEach(function (ev) { drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove("over"); }); });
  drop.addEventListener("drop", async function (e) {
    e.preventDefault();
    var dt = e.dataTransfer;
    var entries = [];
    if (dt.items) {
      for (var i = 0; i < dt.items.length; i++) {
        var en = dt.items[i].webkitGetAsEntry && dt.items[i].webkitGetAsEntry();
        if (en) entries.push(en);
      }
    }
    if (entries.length === 1 && entries[0].isFile && /\.zip$/i.test(entries[0].name)) {
      var z = await new Promise(function (res, rej) { entries[0].file(res, rej); });
      state.zip = z; state.files = null; setPicked("Selected zip: " + z.name); return;
    }
    if (entries.length) {
      var collected = [];
      for (var j = 0; j < entries.length; j++) { await walkEntry(entries[j], "", collected); }
      await useFileList(collected);
      return;
    }
    if (dt.files && dt.files.length) { await useFileList(dt.files); }
  });

  function hideError() { $("error").classList.remove("on"); }
  function showError(msg) { $("error").textContent = msg; $("error").classList.add("on"); }

  async function check() {
    hideError();
    var url = "/api/review?lane=" + encodeURIComponent(lane);
    var opts;
    if (state.tab === "drop") {
      if (state.zip) {
        opts = { method: "POST", headers: { "Content-Type": "application/zip" }, body: state.zip };
      } else if (state.files && state.files.length) {
        opts = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lane: lane, files: state.files }) };
      } else {
        return showError("Please drop or choose a project folder or .zip file first.");
      }
    } else if (state.tab === "github") {
      var gh = $("gh-url").value.trim();
      if (!gh) return showError("Please paste a public GitHub link.");
      var payload = { lane: lane, github_url: gh };
      var br = $("gh-branch").value.trim();
      if (br) payload.branch = br;
      opts = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) };
    } else {
      var code = $("paste-code").value;
      if (!code.trim()) return showError("Please paste some code first.");
      var name = $("paste-name").value.trim() || $("paste-name").defaultValue || "code.txt";
      opts = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ lane: lane, files: [{ path: name, content: code }] }) };
    }
    $("check").disabled = true;
    $("loading").classList.add("on");
    $("report").hidden = true;
    try {
      var res = await fetch(url, opts);
      var body = await res.json().catch(function () { return { error: "Unexpected server response." }; });
      if (!res.ok) { showError(body.error || ("Something went wrong (HTTP " + res.status + ").")); return; }
      render(body);
    } catch (err) {
      showError("Could not reach the checker. Please check your connection and try again.");
    } finally {
      $("check").disabled = false;
      $("loading").classList.remove("on");
    }
  }
  $("check").addEventListener("click", check);

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function plural(n, w) { return n + " " + w + (n === 1 ? "" : "s"); }

  function findingCard(f, multiLane) {
    var warn = f.severity !== "error";
    var card = el("div", "finding" + (warn ? " warning" : ""));
    var top = el("div", "top");
    top.appendChild(el("span", "pill", f.rule_id || ""));
    if (multiLane && f.lane) {
      top.appendChild(el("span", "lane-badge", f.lane));
    }
    var loc = f.file || ".";
    if (f.line) loc += ":" + f.line;
    top.appendChild(el("span", "loc", loc));
    card.appendChild(top);
    card.appendChild(el("div", "", f.message || ""));
    if (f.why_it_matters) {
      var why = el("div", "why");
      why.appendChild(el("b", "", "Why this matters: "));
      why.appendChild(document.createTextNode(f.why_it_matters));
      card.appendChild(why);
    }
    if (f.fix_hint) {
      var fix = el("div", "fix");
      fix.appendChild(el("b", "", "How to fix: "));
      fix.appendChild(document.createTextNode(f.fix_hint));
      card.appendChild(fix);
    }
    return card;
  }

  function render(r) {
    var box = $("report");
    box.innerHTML = "";
    var banner = el("div", "banner " + (r.passed ? "pass" : "fail"));
    banner.appendChild(el("div", "status", r.passed ? "PASS" : "NEEDS FIXES"));
    banner.appendChild(el("div", "counts", plural(r.error_count, "must-fix issue") + ", " + plural(r.warning_count, "optional tip")));
    box.appendChild(banner);
    var actions = el("div", "actions");
    var copy = el("button", "btn", "Copy Report for AI / Discord");
    copy.type = "button";
    copy.addEventListener("click", function () {
      var text = r.markdown_report || "";
      var done = function () { copy.textContent = "Copied!"; setTimeout(function () { copy.textContent = "Copy Report for AI / Discord"; }, 1800); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () { fallbackCopy(text); done(); });
      } else { fallbackCopy(text); done(); }
    });
    actions.appendChild(copy);
    box.appendChild(actions);

    var errors = r.findings.filter(function (f) { return f.severity === "error"; });
    var tips = r.findings.filter(function (f) { return f.severity !== "error"; });
    box.appendChild(el("h2", "", "Must Fix (Hard Rules)"));
    if (!errors.length) box.appendChild(el("p", "none", "Nothing to fix. Nice work!"));
    var multiLane = Array.isArray(r.lanes) && r.lanes.length > 1;
    errors.forEach(function (f) { box.appendChild(findingCard(f, multiLane)); });
    box.appendChild(el("h2", "", "Good Practice Tips (Optional)"));
    if (!tips.length) box.appendChild(el("p", "none", "No tips this time."));
    tips.forEach(function (f) { box.appendChild(findingCard(f, multiLane)); });
    box.hidden = false;
    box.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function fallbackCopy(text) {
    var ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); } catch (e) {}
    document.body.removeChild(ta);
  }
})();
</script>
</body>
</html>
"""


def _paste_default(lane: Any) -> str:
    """Suggest a file name for the paste tab from the lane's tags and rules, without hardcoding a domain."""
    text = " ".join(getattr(lane, "tags", []) or []) + " " + (getattr(lane, "rules_markdown", "") or "")
    if re.search(r"\.lua\b|\blua\b", text, re.IGNORECASE):
        return "MyFile.lua"
    if re.search(r"\.py\b|\bpython\b", text, re.IGNORECASE):
        return "my_file.py"
    return "MyFile.txt"


def render_index(service: ReviewService, requested_lane: str | None) -> str:
    lanes = service.loader.list_lanes()
    names = [lane.name for lane in lanes]
    active = service.default_lane
    if requested_lane == "all" and len(names) > 1:
        active = ",".join(names)
    elif requested_lane:
        parts = [p.strip() for p in requested_lane.split(",") if p.strip()]
        if parts and all(p in names for p in parts):
            active = ",".join(dict.fromkeys(parts))
    active_lane = next((lane for lane in lanes if lane.name == active), None)
    title = "Code Checker" + (f" - {active_lane.title}" if active_lane else (" - Combined Checkers" if "," in active else ""))
    payload = {
        "active": active,
        "default": service.default_lane,
        "lanes": [{"name": l.name, "title": l.title, "description": l.description} for l in lanes],
    }
    data = json.dumps(payload).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return (INDEX_HTML.replace("__TITLE__", html.escape(title))
            .replace("__PASTE_DEFAULT__", html.escape(_paste_default(active_lane), quote=True))
            .replace("__LANE_DATA__", data))


class ReviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], service: ReviewService, limiter: RateLimiter,
                 trust_proxy: bool = False, max_connections: int = MAX_CONCURRENT_CONNECTIONS) -> None:
        self.service = service
        self.limiter = limiter
        self.trust_proxy = trust_proxy
        self._slots = threading.BoundedSemaphore(max(1, max_connections))
        super().__init__(address, ReviewHandler)

    def process_request(self, request: Any, client_address: Any) -> None:
        # Bound concurrent connections so a flood of slow clients cannot spawn unlimited threads.
        if not self._slots.acquire(blocking=False):
            try:
                body = b'{"error": "The checker is busy. Please try again in a moment."}'
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                                b"Content-Length: " + str(len(body)).encode() + b"\r\nRetry-After: 5\r\n"
                                b"Connection: close\r\n\r\n" + body)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class ReviewHandler(BaseHTTPRequestHandler):
    server: ReviewHTTPServer
    server_version = "lane-coder/" + __version__
    sys_version = ""
    timeout = 30

    def setup(self) -> None:
        super().setup()
        # Total wall-clock budget for reading one request (headers plus body), so a slowloris
        # client that trickles bytes cannot hold a thread open indefinitely.
        self._read_deadline = time.monotonic() + READ_DEADLINE_SEC
        self._deadline_timer = threading.Timer(READ_DEADLINE_SEC, self._expire_read)
        self._deadline_timer.daemon = True
        self._deadline_timer.start()

    def _expire_read(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _cancel_read_deadline(self) -> None:
        timer = getattr(self, "_deadline_timer", None)
        if timer is not None:
            timer.cancel()

    def finish(self) -> None:
        self._cancel_read_deadline()
        try:
            super().finish()
        except OSError:
            pass

    def _remaining_read_time(self) -> float:
        return self._read_deadline - time.monotonic()

    def handle_one_request(self) -> None:
        self._read_deadline = time.monotonic() + READ_DEADLINE_SEC
        try:
            super().handle_one_request()
        except (TimeoutError, socket.timeout):
            self.close_connection = True

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("LANE_CODER_QUIET"):
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in CORS_HEADERS.items():
            self.send_header(k, v)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: Any, extra: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(payload, indent=2).encode("utf-8"), "application/json; charset=utf-8", extra)

    def _client_key(self) -> str:
        if self.server.trust_proxy:
            fwd = self.headers.get("X-Forwarded-For", "")
            if fwd:
                # The rightmost entry is the one appended by our trusted proxy. Anything to the
                # left can be supplied by the client and spoofed.
                hops = [h.strip() for h in fwd.split(",") if h.strip()]
                if hops:
                    return hops[-1][:100]
        return self.client_address[0]

    def _read_body(self, limit: int) -> bytes:
        length = self.headers.get("Content-Length")
        if length is None:
            raise ReviewError(411, "Content-Length header is required.")
        try:
            n = int(length)
        except ValueError:
            raise ReviewError(400, "Invalid Content-Length header.") from None
        if n < 0:
            raise ReviewError(400, "Invalid Content-Length header.")
        if n > limit:
            raise ReviewError(413, "The upload is too large.")
        chunks: list[bytes] = []
        remaining = n
        while remaining > 0:
            left = self._remaining_read_time()
            if left <= 0:
                self.close_connection = True
                raise ReviewError(408, "The request took too long to send.")
            try:
                self.connection.settimeout(min(float(self.timeout or 30), left))
                chunk = self.rfile.read1(min(64 * 1024, remaining))
            except (TimeoutError, socket.timeout):
                self.close_connection = True
                raise ReviewError(408, "The request took too long to send.") from None
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        self._cancel_read_deadline()
        return b"".join(chunks)

    def _rate_limited(self, cost: int = 1) -> bool:
        if self.server.limiter.allow(self._client_key(), cost=cost):
            return False
        self._json(429, {"error": "Too many checks from your connection. Please wait a minute and try again."},
                   {"Retry-After": str(int(self.server.limiter.window_sec))})
        return True

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._cancel_read_deadline()
        self._send(204, b"", "text/plain")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        self._cancel_read_deadline()
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        query = parse_qs(parts.query)
        service = self.server.service
        if path == "/":
            page = render_index(service, (query.get("lane") or [None])[0])
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8",
                       {"Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                                   "script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
                                                   "frame-ancestors 'none'"})
        elif path == "/healthz":
            self._json(200, {"ok": True, "lanes": [l.name for l in service.loader.list_lanes()],
                             "default_lane": service.default_lane})
        elif path == "/api/lanes":
            self._json(200, {"default_lane": service.default_lane, "lanes": service.lanes()})
        elif path == "/mcp":
            self._json(405, {"error": "Send JSON-RPC requests with POST /mcp."}, {"Allow": "POST, OPTIONS"})
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._json(404, {"error": "Not found."})

    def do_POST(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        query = parse_qs(parts.query)
        try:
            if path == "/api/review":
                if self._rate_limited():
                    return
                self._handle_review(query)
            elif path == "/mcp":
                self._handle_mcp()
            else:
                self._json(404, {"error": "Not found."})
        except ReviewError as exc:
            self._json(exc.status, {"error": exc.message})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            self._json(500, {"error": f"Internal server error ({type(exc).__name__})."})

    def _handle_review(self, query: dict[str, list[str]]) -> None:
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        lane: Any = (query.get("lane") or [None])[0]
        lanes: Any = (query.get("lanes") or [None])[0]
        service = self.server.service
        if ctype in ("application/zip", "application/x-zip-compressed", "application/octet-stream"):
            body = self._read_body(MAX_ZIP_COMPRESSED)
            if not body:
                raise ReviewError(400, "The zip upload was empty.")
            result = service.review(lane=lane, lanes=lanes, zip_bytes=body)
        elif ctype in ("application/json", ""):
            body = self._read_body(MAX_JSON_BODY)
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ReviewError(400, "The request body is not valid JSON.") from None
            if not isinstance(payload, dict):
                raise ReviewError(400, "The JSON body must be an object.")
            lane = payload.get("lane") if payload.get("lane") is not None else lane
            lanes = payload.get("lanes") if payload.get("lanes") is not None else lanes
            if payload.get("github_url") is not None:
                if payload.get("files") is not None:
                    raise ReviewError(400, "Send either 'files' or 'github_url', not both.")
                result = service.review(lane=lane, lanes=lanes, github_url=payload.get("github_url"), branch=payload.get("branch"))
            elif payload.get("files") is not None:
                result = service.review(lane=lane, lanes=lanes, files=payload.get("files"))
            else:
                raise ReviewError(400, "Send a 'files' list or a 'github_url'.")
        else:
            raise ReviewError(415, "Unsupported Content-Type. Use application/zip or application/json.")
        self._json(200, result)

    def _handle_mcp(self) -> None:
        body = self._read_body(MAX_JSON_BODY)
        try:
            request = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, _rpc_error(None, -32700, "Parse error"))
            return
        if isinstance(request, list):
            if not request or len(request) > MAX_MCP_BATCH:
                if self._rate_limited():
                    return
                self._json(400, _rpc_error(None, -32600,
                                           f"Invalid request: a batch must contain 1 to {MAX_MCP_BATCH} requests"))
                return
            # Every item in a batch counts against the per-client rate limit.
            if self._rate_limited(cost=len(request)):
                return
            responses = [r for r in (handle_mcp(self.server.service, item) for item in request) if r is not None]
            if not responses:
                self._send(202, b"", "application/json")
                return
            self._json(200, responses)
            return
        if self._rate_limited():
            return
        response = handle_mcp(self.server.service, request)
        if response is None:
            self._send(202, b"", "application/json")
            return
        self._json(200, response)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def make_server(host: str = "127.0.0.1", port: int = 8080, default_lane: str | None = None,
                lanes_dir: str | Path | None = None, rate_limit: int | None = None,
                rate_window: float | None = None) -> ReviewHTTPServer:
    service = ReviewService(lanes_dir, default_lane)
    limiter = RateLimiter(
        limit=rate_limit if rate_limit is not None else _env_int("LANE_CODER_RATE_LIMIT", 20),
        window_sec=rate_window if rate_window is not None else float(_env_int("LANE_CODER_RATE_WINDOW", 60)),
    )
    return ReviewHTTPServer((host, port), service, limiter,
                            trust_proxy=os.environ.get("LANE_CODER_TRUST_PROXY") == "1")


def serve(host: str = "127.0.0.1", port: int = 8080, default_lane: str | None = None,
          lanes_dir: str | Path | None = None) -> None:
    httpd = make_server(host, port, default_lane, lanes_dir)
    bound_host, bound_port = httpd.server_address[:2]
    print(f"lane-coder web checker on http://{bound_host}:{bound_port} "
          f"(default lane: {httpd.service.default_lane})", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()

