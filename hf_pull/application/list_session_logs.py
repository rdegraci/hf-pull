"""List and tail hf-pull app-dir log files for the operator Logs view."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from hf_pull.logging_setup import logs_dir
from hf_pull.paths import ensure_app_dir, get_app_dir

DEFAULT_TAIL_LINES = 200
MAX_TAIL_LINES = 2000
_ALLOWED_SUFFIXES = {".log"}


@dataclass(frozen=True)
class LogFileInfo:
    """One log file under the app-dir logs directory."""

    name: str
    size_bytes: int
    modified_at: str


@dataclass(frozen=True)
class LogTail:
    """Recent lines from one allowed log file."""

    name: str
    lines: list[str]
    line_count: int
    exists: bool
    truncated: bool = False


def _logs_root(app_dir: Path | None = None) -> Path:
    root = logs_dir(app_dir if app_dir is not None else get_app_dir()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_log_path(name: str, *, app_dir: Path | None = None) -> Path | None:
    """Resolve a basename under logs/; reject traversal and non-log names."""
    raw = (name or "").strip()
    if not raw or raw in {".", ".."} or "/" in raw or "\\" in raw:
        return None
    if Path(raw).name != raw:
        return None
    if Path(raw).suffix.lower() not in _ALLOWED_SUFFIXES:
        return None
    root = _logs_root(app_dir)
    candidate = (root / raw).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def list_log_files(*, app_dir: Path | None = None) -> list[LogFileInfo]:
    """Return log files newest-first (mtime)."""
    if app_dir is None:
        ensure_app_dir()
    root = _logs_root(app_dir)
    items: list[LogFileInfo] = []
    for path in root.iterdir():
        if not path.is_file():
            continue
        if path.suffix.lower() not in _ALLOWED_SUFFIXES:
            continue
        if path.name.startswith("."):
            continue
        stat = path.stat()
        modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
        items.append(
            LogFileInfo(
                name=path.name,
                size_bytes=int(stat.st_size),
                modified_at=modified,
            )
        )
    items.sort(key=lambda item: item.modified_at, reverse=True)
    return items


def _clamp_lines(lines: int | None) -> int:
    if lines is None:
        return DEFAULT_TAIL_LINES
    try:
        value = int(lines)
    except (TypeError, ValueError):
        return DEFAULT_TAIL_LINES
    if value < 1:
        return DEFAULT_TAIL_LINES
    return min(value, MAX_TAIL_LINES)


def read_log_tail(
    name: str,
    *,
    app_dir: Path | None = None,
    lines: int | None = None,
) -> LogTail:
    """Return the last N lines of an allowed log file (empty if missing)."""
    limit = _clamp_lines(lines)
    path = _safe_log_path(name, app_dir=app_dir)
    if path is None:
        return LogTail(name=name or "", lines=[], line_count=0, exists=False)
    if not path.is_file():
        return LogTail(name=path.name, lines=[], line_count=0, exists=False)

    text = path.read_text(encoding="utf-8", errors="replace")
    all_lines = text.splitlines()
    truncated = len(all_lines) > limit
    tail = all_lines[-limit:] if truncated else all_lines
    return LogTail(
        name=path.name,
        lines=tail,
        line_count=len(tail),
        exists=True,
        truncated=truncated,
    )


def default_log_name(*, app_dir: Path | None = None) -> str | None:
    """Prefer the newest session-*.log when present, else daemon.log."""
    files = list_log_files(app_dir=app_dir)
    if not files:
        return None
    for item in files:
        if item.name.startswith("session-") and item.name.endswith(".log"):
            return item.name
    for item in files:
        if item.name == "daemon.log":
            return item.name
    return files[0].name
