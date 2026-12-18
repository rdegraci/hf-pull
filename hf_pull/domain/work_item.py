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
    local_size: int = 0

    @property
    def needs_download(self) -> bool:
        """True when this item should be queued for transfer."""
        return self.status.needs_download

    def queue_sort_key(self) -> tuple[int, str]:
        """Largest expected size first; repository path ascending for ties.

        Ordering uses expected Hub size, not current on-disk bytes, so a large
        missing shard sorts ahead of a smaller partial already on disk.
        """
        return (-self.file.expected_size, self.file.path)
