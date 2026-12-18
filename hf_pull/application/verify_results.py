"""verify_results: read saved Verify outcomes for labels and Update."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

RESULT_VERIFIED = "verified"
RESULT_FAILED = "failed"
RESULT_MISSING = "missing"
RESULT_UNCHECKED = "unchecked"
RESULT_PENDING = "pending"

STATE_RUNNING = "running"
STATE_DONE = "done"
STATE_CANCELLED = "cancelled"
STATE_ERROR = "error"

_FILE_LABELS = {
    RESULT_VERIFIED: "verified",
    RESULT_FAILED: "failed",
    RESULT_MISSING: "missing",
    RESULT_UNCHECKED: "not checked",
    RESULT_PENDING: "",
}


def load_record(store: Any, repo_id: str) -> dict[str, Any]:
    """Return the saved Verify record, or ``{}`` when the store has none."""
    loader = getattr(store, "load_verify_record", None)
    if not callable(loader):
        return {}
    try:
        record = loader(repo_id)
    except (OSError, ValueError, KeyError):
        return {}
    return record if isinstance(record, dict) else {}


def stat_matches(path: Path, entry: Mapping[str, Any]) -> bool:
    """True when ``path`` still has the size and mtime saved in ``entry``."""
    try:
        info = os.stat(path)
    except OSError:
        return False
    return (
        entry.get("size") == info.st_size
        and entry.get("mtime_ns") == info.st_mtime_ns
    )


def failed_paths(store: Any, repo_id: str) -> set[str]:
    """Files whose last Verify failed and that have not changed since.

    Update treats these as incomplete so it downloads them again; once a
    file is replaced its mtime changes and it drops out of this set.
    """
    record = load_record(store, repo_id)
    files = record.get("files")
    if not isinstance(files, Mapping):
        return set()
    model_dir = Path(store.model_dir(repo_id))
    rejected: set[str] = set()
    for rel, entry in files.items():
        if not isinstance(entry, Mapping) or entry.get("result") != RESULT_FAILED:
            continue
        if stat_matches(model_dir / rel, entry):
            rejected.add(str(rel))
    return rejected


def summary_label(record: Mapping[str, Any]) -> str:
    """Row label for a model's last saved Verify (no live run)."""
    state = record.get("state")
    if not state:
        return ""
    if state == STATE_RUNNING:
        return "verify interrupted"
    if state == STATE_CANCELLED:
        return "verify cancelled"
    if state == STATE_ERROR:
        return "verify error"
    files = record.get("files")
    counts = {key: 0 for key in _FILE_LABELS}
    if isinstance(files, Mapping):
        for entry in files.values():
            if isinstance(entry, Mapping):
                result = entry.get("result")
                if result in counts:
                    counts[result] += 1
    if counts[RESULT_FAILED]:
        return f"{counts[RESULT_FAILED]} failed"
    if counts[RESULT_MISSING]:
        return f"{counts[RESULT_MISSING]} missing"
    if counts[RESULT_UNCHECKED]:
        return f"verified ({counts[RESULT_UNCHECKED]} not checked)"
    return "verified"


def file_label(record: Mapping[str, Any], relative_path: str) -> str:
    """Per-file label from the last saved Verify (no live run)."""
    files = record.get("files")
    if not isinstance(files, Mapping):
        return ""
    entry = files.get(relative_path)
    if not isinstance(entry, Mapping):
        return ""
    return _FILE_LABELS.get(str(entry.get("result")), "")
