"""RepoFile: repository-relative path, expected size, and optional digest."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RepoFile:
    """Describe a repository-relative file path, expected byte size, and
    optional digest.
    """

    path: str
    expected_size: int
    digest: str | None = None
