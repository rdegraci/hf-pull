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

    @property
    def needs_download(self) -> bool:
        """True when the file belongs in the download work queue."""
        return self is FileStatus.INCOMPLETE or self is FileStatus.MISSING

    @classmethod
    def classify(
        cls,
        *,
        present: bool,
        incomplete_artifact: bool,
        verified: bool,
    ) -> FileStatus:
        """Map local presence, staged partials, and verification to a status.

        Verified files are complete (skipped on later runs). A staged partial
        without a final file is incomplete. Absent files with no partial are
        missing. Present but unverified files are incomplete.
        """
        if verified:
            return cls.COMPLETE
        if not present and not incomplete_artifact:
            return cls.MISSING
        return cls.INCOMPLETE
