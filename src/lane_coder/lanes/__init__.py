"""Discover and load pluggable domain lanes from disk."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

import yaml

from lane_coder.lanes.models import Finding, LaneSpec, ReviewReport, merge_reports, parse_lane_names

__all__ = [
    "Finding",
    "LaneLoader",
    "LANE_NAME_RE",
    "LaneSpec",
    "ReviewReport",
    "default_lanes_dir",
    "is_valid_lane_name",
    "merge_reports",
    "parse_lane_names",
]


# Strict lane names: letters, digits, dash, underscore. Rejects '.', '..', slashes, and absolute paths.
LANE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def is_valid_lane_name(name: object) -> bool:
    return isinstance(name, str) and LANE_NAME_RE.fullmatch(name) is not None


def default_lanes_dir() -> Path:
    """Resolve the repository's default lanes/ directory."""
    pkg_root = Path(__file__).resolve().parents[3]
    candidate = pkg_root / "lanes"
    if candidate.is_dir():
        return candidate
    cwd_candidate = Path.cwd() / "lanes"
    if cwd_candidate.is_dir():
        return cwd_candidate
    return candidate


class LaneLoader:
    def __init__(self, lanes_dir: str | Path | None = None) -> None:
        self.lanes_dir = Path(lanes_dir).resolve() if lanes_dir else default_lanes_dir()

    def list_lanes(self) -> list[LaneSpec]:
        if not self.lanes_dir.is_dir():
            return []
        specs: list[LaneSpec] = []
        for entry in sorted(self.lanes_dir.iterdir()):
            if entry.is_dir() and (entry / "lane.yaml").is_file():
                specs.append(self._load_dir(entry))
        return specs

    def get(self, name: str) -> LaneSpec:
        if not is_valid_lane_name(name):
            raise KeyError(f"Unknown lane '{name}'. Lane names may only contain letters, digits, '-' and '_'.")
        lane_dir = self.lanes_dir / name
        if lane_dir.is_symlink() or not (lane_dir / "lane.yaml").is_file():
            available = [item.name for item in self.list_lanes()]
            raise KeyError(f"Unknown lane '{name}'. Available lanes: {', '.join(available) or 'none'}")
        return self._load_dir(lane_dir)

    def _load_dir(self, lane_dir: Path) -> LaneSpec:
        meta: dict[str, Any] = yaml.safe_load((lane_dir / "lane.yaml").read_text(encoding="utf-8")) or {}
        system_prompt_path = lane_dir / "system_prompt.md"
        rules_path = lane_dir / "rules.md"
        system_prompt = system_prompt_path.read_text(encoding="utf-8").strip() if system_prompt_path.is_file() else ""
        rules_markdown = rules_path.read_text(encoding="utf-8").strip() if rules_path.is_file() else ""
        review_fn = self._load_reviewer(lane_dir)
        return LaneSpec(
            name=str(meta.get("name") or lane_dir.name),
            title=str(meta.get("title") or lane_dir.name),
            description=str(meta.get("description") or ""),
            version=str(meta.get("version") or "0.1.0"),
            tags=[str(t) for t in meta.get("tags", [])],
            directory=lane_dir,
            system_prompt=system_prompt,
            rules_markdown=rules_markdown,
            review_fn=review_fn,
        )

    @staticmethod
    def _load_reviewer(lane_dir: Path):
        checks_path = lane_dir / "checks.py"
        if not checks_path.is_file():
            return None
        module_name = f"lane_coder_lane_{lane_dir.name.replace('-', '_')}"
        spec = importlib.util.spec_from_file_location(module_name, checks_path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return getattr(module, "review_workspace", None)
