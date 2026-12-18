"""RepoFile: repository-relative path, expected size, and optional digest."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RepoFile:
    """Describe a repository-relative file path, expected byte size, and
    optional digest.

    ``resolve_url`` is the revision-pinned Hub resolve URL when inventory
    produced this entry. ``revision`` is the commit SHA (or pinned revision)
    used for that inventory so every file shares one revision.
    """

    path: str
    expected_size: int
    digest: str | None = None
    resolve_url: str | None = None
    revision: str | None = None
