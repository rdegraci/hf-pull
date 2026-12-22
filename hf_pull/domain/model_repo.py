"""ModelRepo: Hub repository identity and local folder association."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from hf_pull.domain.repo_file import RepoFile


@dataclass(frozen=True)
class FileOutcome:
    """Durable per-file transfer outcome stored with a model library record."""

    path: str
    outcome: str | None = None
    status: str | None = None
    expected_size: int = 0
    progress_bytes: int = 0
    transfer_path: str | None = None
    retry_count: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "outcome": self.outcome,
            "status": self.status,
            "expected_size": int(self.expected_size),
            "progress_bytes": int(self.progress_bytes),
            "transfer_path": self.transfer_path,
            "retry_count": int(self.retry_count),
            "error": self.error,
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> FileOutcome:
        path = str(data.get("path", "")).strip()
        if not path:
            raise ValueError("FileOutcome.path must be a non-empty string")
        return cls(
            path=path,
            outcome=_optional_str(data.get("outcome")),
            status=_optional_str(data.get("status")),
            expected_size=int(data.get("expected_size", 0) or 0),
            progress_bytes=int(data.get("progress_bytes", 0) or 0),
            transfer_path=_optional_str(data.get("transfer_path")),
            retry_count=int(data.get("retry_count", 0) or 0),
            error=_optional_str(data.get("error")),
        )


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text


@dataclass(frozen=True)
class ModelRepo:
    """Identify a Hugging Face Hub model repository by repo ID and associate
    it with its local model folder.

    ``inventory`` is the last Hub file list persisted for this model.
    ``file_outcomes`` maps repository-relative paths to the last known
    per-file transfer outcomes so a fresh store can reopen the same record.
    ``include`` holds optional file patterns (see ``file_filter``); empty
    means the whole repository.
    """

    repo_id: str
    local_dir: Path
    inventory: tuple[RepoFile, ...] = ()
    file_outcomes: Mapping[str, FileOutcome] = field(default_factory=dict)
    include: tuple[str, ...] = ()

    def outcome_for(self, relative_path: str) -> FileOutcome | None:
        """Return the durable outcome for ``relative_path``, if any."""
        return self.file_outcomes.get(relative_path)

    def with_inventory(self, inventory: Sequence[RepoFile]) -> ModelRepo:
        """Return a copy with a replaced inventory tuple."""
        return ModelRepo(
            repo_id=self.repo_id,
            local_dir=self.local_dir,
            inventory=tuple(inventory),
            file_outcomes=dict(self.file_outcomes),
            include=self.include,
        )

    def with_file_outcome(self, outcome: FileOutcome) -> ModelRepo:
        """Return a copy with one file outcome inserted or replaced."""
        outcomes = dict(self.file_outcomes)
        outcomes[outcome.path] = outcome
        return ModelRepo(
            repo_id=self.repo_id,
            local_dir=self.local_dir,
            inventory=self.inventory,
            file_outcomes=outcomes,
            include=self.include,
        )

    def with_file_outcomes(
        self, outcomes: Mapping[str, FileOutcome]
    ) -> ModelRepo:
        """Return a copy with replaced per-file outcomes."""
        return ModelRepo(
            repo_id=self.repo_id,
            local_dir=self.local_dir,
            inventory=self.inventory,
            file_outcomes=dict(outcomes),
            include=self.include,
        )

    def with_include(self, include: Sequence[str]) -> ModelRepo:
        """Return a copy with replaced include patterns."""
        return ModelRepo(
            repo_id=self.repo_id,
            local_dir=self.local_dir,
            inventory=self.inventory,
            file_outcomes=dict(self.file_outcomes),
            include=tuple(include),
        )
