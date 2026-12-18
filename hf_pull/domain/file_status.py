"""FileStatus: complete / incomplete / missing classification."""

from __future__ import annotations

from enum import Enum


class FileStatus(Enum):
    """Classify a repository file as complete, incomplete, or missing based on
    local presence and verification.
    """

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    MISSING = "missing"
