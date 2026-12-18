"""DownloadStore: persistent model library folders under download.dest_dir."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from hf_pull.domain.model_repo import ModelRepo

_LIBRARY_FILENAME = ".hf_pull_library.json"
_STAGED_SUFFIX = ".part"


class DownloadStore:
    """Manage persistent model library records and per-model folders under the
    operator-selected download.dest_dir, defaulting to <appdir>/downloads when
    unset or empty. Inspect local file presence and byte sizes, detect incomplete
    artifacts, report on-disk usage, and remove model folders on command.
    """

    def __init__(self, dest_dir: Path | str) -> None:
        self.dest_dir = Path(dest_dir).expanduser().resolve()
        self.dest_dir.mkdir(parents=True, exist_ok=True)

    def _library_path(self) -> Path:
        return self.dest_dir / _LIBRARY_FILENAME

    def _load_library(self) -> list[str]:
        path = self._library_path()
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if isinstance(item, str) and item.strip()]

    def _save_library(self, repo_ids: list[str]) -> None:
        path = self._library_path()
        tmp = path.with_suffix(path.suffix + ".tmp")
        payload = json.dumps(repo_ids, indent=2, sort_keys=False) + "\n"
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _normalize_repo_id(repo_id: str) -> str:
        text = str(repo_id).strip()
        if not text:
            raise ValueError("repo_id must be a non-empty string")
        return text

    def list_repo_ids(self) -> list[str]:
        """Return durable library repo IDs in registration order."""
        return list(self._load_library())

    def has_model(self, repo_id: str) -> bool:
        """Return True when the library has a durable row for repo_id."""
        return self._normalize_repo_id(repo_id) in self._load_library()

    def ensure_model(self, repo_id: str) -> ModelRepo:
        """Persist a library row and model folder; idempotent for existing rows."""
        normalized = self._normalize_repo_id(repo_id)
        ids = self._load_library()
        if normalized not in ids:
            ids.append(normalized)
            self._save_library(ids)
        local_dir = self.model_dir(normalized)
        local_dir.mkdir(parents=True, exist_ok=True)
        return ModelRepo(repo_id=normalized, local_dir=local_dir)

    def model_dir(self, repo_id: str) -> Path:
        """Return the local folder path for a model repository."""
        normalized = self._normalize_repo_id(repo_id)
        return self.dest_dir.joinpath(*normalized.split("/"))

    def local_size(self, repo_id: str) -> int:
        """Return total on-disk bytes for a model folder."""
        root = self.model_dir(repo_id)
        if not root.is_dir():
            return 0
        total = 0
        for path in root.rglob("*"):
            if path.is_file():
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
        return total

    def inspect_file(self, repo_id: str, relative_path: str) -> dict[str, Any]:
        """Return presence and byte size for one repository-relative path."""
        final = self.model_dir(repo_id) / relative_path
        staged = final.with_name(final.name + _STAGED_SUFFIX)
        present = final.is_file()
        incomplete = (not present) and staged.is_file()
        size = 0
        if present:
            try:
                size = final.stat().st_size
            except OSError:
                size = 0
        elif staged.is_file():
            try:
                size = staged.stat().st_size
            except OSError:
                size = 0
        return {
            "present": present,
            "size": size,
            "incomplete": incomplete,
            "incomplete_artifact": incomplete,
        }

    def remove_model(self, repo_id: str) -> None:
        """Remove the model folder and its library record."""
        normalized = self._normalize_repo_id(repo_id)
        ids = [item for item in self._load_library() if item != normalized]
        self._save_library(ids)
        path = self.model_dir(normalized)
        if path.exists():
            shutil.rmtree(path)
