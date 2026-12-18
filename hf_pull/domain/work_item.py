"""WorkItem: queued incomplete or missing file ordered by size."""

from __future__ import annotations

from dataclasses import dataclass

from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile


@dataclass(frozen=True)
class WorkItem:
    """Represent an incomplete or missing file in a download queue ordered by
    descending expected byte size.
    """

    file: RepoFile
    status: FileStatus
