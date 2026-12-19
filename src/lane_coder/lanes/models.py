"""Data models for pluggable domain lanes and structural reviews."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str  # "error" or "warning"
    file: str
    message: str
    line: int | None = None
    fix_hint: str = ""
    why_it_matters: str = ""
    lane: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if not data["lane"]:
            data.pop("lane", None)
        return data


@dataclass
class ReviewReport:
    lane: str
    workspace: str
    passed: bool
    findings: list[Finding] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)
    lanes: list[str] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for item in self.findings if item.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for item in self.findings if item.severity == "warning")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "lane": self.lane,
            "workspace": self.workspace,
            "passed": self.passed,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "checks_run": self.checks_run,
            "findings": [item.to_dict() for item in self.findings],
        }
        if self.lanes:
            data["lanes"] = list(self.lanes)
        return data

    def format_text(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        multi = len(self.lanes) > 1
        lines = [
            f"Lane review [{self.lane}]: {status} ({self.error_count} errors, {self.warning_count} warnings)",
            f"Checks run: {', '.join(self.checks_run) if self.checks_run else 'none'}",
        ]
        for f in self.findings:
            loc = f"{f.file}:{f.line}" if f.line else f.file
            lane_tag = f"[{f.lane}] " if multi and f.lane else ""
            lines.append(f"- [{f.severity.upper()}] {lane_tag}{f.rule_id} ({loc}): {f.message}")
            if f.why_it_matters:
                lines.append(f"  Why this matters: {f.why_it_matters}")
            if f.fix_hint:
                lines.append(f"  Fix: {f.fix_hint}")
        return "\n".join(lines)


def parse_lane_names(raw: Any, default: str | None = None) -> list[str]:
    """Parse a single lane name, comma-separated names, or a list of names into a deduplicated list."""
    items: list[str] = []
    if raw is None or raw == "" or raw == []:
        if default:
            raw = [default]
        else:
            return []
    if isinstance(raw, str):
        candidates = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        candidates = []
        for entry in raw:
            if not isinstance(entry, str):
                raise ValueError("Lane names must be strings.")
            candidates.extend(entry.split(","))
    else:
        raise ValueError("Lane must be a string or a list of strings.")
    for item in candidates:
        name = item.strip()
        if name and name not in items:
            items.append(name)
    return items


def merge_reports(reports: list[ReviewReport]) -> ReviewReport:
    """Combine one or more lane ReviewReports into a single report."""
    if not reports:
        raise ValueError("At least one ReviewReport is required.")
    if len(reports) == 1:
        single = reports[0]
        if not single.lanes:
            single.lanes = [single.lane]
        return single

    lane_names = [r.lane for r in reports]
    checks_run: list[str] = []
    merged_findings: list[Finding] = []
    for r in reports:
        for check in r.checks_run:
            if check not in checks_run:
                checks_run.append(check)
        for f in r.findings:
            merged_findings.append(
                Finding(
                    rule_id=f.rule_id,
                    severity=f.severity,
                    file=f.file,
                    message=f.message,
                    line=f.line,
                    fix_hint=f.fix_hint,
                    why_it_matters=f.why_it_matters,
                    lane=f.lane or r.lane,
                )
            )
    merged_findings.sort(key=lambda f: (f.severity != "error", f.file, f.line or 0, f.rule_id))
    return ReviewReport(
        lane=",".join(lane_names),
        lanes=lane_names,
        workspace=reports[0].workspace,
        passed=all(r.passed for r in reports),
        findings=merged_findings,
        checks_run=checks_run,
    )


@dataclass
class LaneSpec:
    name: str
    title: str
    description: str
    version: str
    tags: list[str]
    directory: Path
    system_prompt: str
    rules_markdown: str
    review_fn: Callable[[Path], ReviewReport] | None = None

    def summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "version": self.version,
            "tags": self.tags,
            "has_reviewer": self.review_fn is not None,
        }
