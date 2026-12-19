"""Workspace path sandboxing to block directory traversal and symlink escapes."""

from __future__ import annotations

from pathlib import Path


class SandboxError(ValueError):
    """Raised when a path escapes the allowed workspace root."""


class WorkspaceSandbox:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        if not self.root.exists() or not self.root.is_dir():
            raise SandboxError(f"Workspace root does not exist or is not a directory: {self.root}")

    def resolve(self, raw_path: str | Path) -> Path:
        candidate = Path(raw_path)
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved = (self.root / candidate).resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise SandboxError(
                f"Path '{raw_path}' resolves outside workspace root '{self.root}'."
            ) from exc
        return resolved

    def relpath(self, path: Path) -> str:
        return str(path.resolve().relative_to(self.root))
