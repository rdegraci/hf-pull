"""DownloadStore: persistent model library folders under download.dest_dir."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class DownloadStore:
    """Manage persistent model library records and per-model folders under the
    operator-selected download.dest_dir, defaulting to <appdir>/downloads when
    unset or empty. Inspect local file presence and byte sizes, detect incomplete
    artifacts, report on-disk usage, and remove model folders on command.
    """

    def model_dir(self, repo_id: str) -> Path:
        """Return the local folder path for a model repository."""
        raise NotImplementedError

    def local_size(self, repo_id: str) -> int:
        """Return total on-disk bytes for a model folder."""
        raise NotImplementedError

    def inspect_file(self, repo_id: str, relative_path: str) -> dict[str, Any]:
        """Return presence and byte size for one repository-relative path."""
        raise NotImplementedError

    def remove_model(self, repo_id: str) -> None:
        """Remove the model folder and its library record."""
        raise NotImplementedError
