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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ReviewReport:
    lane: str
    workspace: str
    passed: bool
    findings: list[Finding] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for item in self.findings if item.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for item in self.findings if item.severity == "warning")

    def to_dict(self) -> dict[str, Any]:
        return {
            "lane": self.lane,
            "workspace": self.workspace,
            "passed": self.passed,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "checks_run": self.checks_run,
            "findings": [item.to_dict() for item in self.findings],
        }

    def format_text(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        lines = [
            f"Lane review [{self.lane}]: {status} ({self.error_count} errors, {self.warning_count} warnings)",
            f"Checks run: {', '.join(self.checks_run) if self.checks_run else 'none'}",
        ]
        for f in self.findings:
            loc = f"{f.file}:{f.line}" if f.line else f.file
            lines.append(f"- [{f.severity.upper()}] {f.rule_id} ({loc}): {f.message}")
            if f.fix_hint:
                lines.append(f"  Fix: {f.fix_hint}")
        return "\n".join(lines)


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
