"""PathPolicy: threshold-based HTTP vs large-file path selection."""

from __future__ import annotations

# Default ~45 GB leaves a safety margin under the Hub ~50 GB HTTP limit.
DEFAULT_SIZE_THRESHOLD_BYTES = 45 * 1024**3


class PathPolicy:
    """Select Xet-disabled HTTP below the configured threshold and the
    large-file path at or above it. Default to approximately 45 GB to leave a
    margin below the Hub's roughly 50 GB HTTP limit.
    """

    def __init__(self, threshold_bytes: int = DEFAULT_SIZE_THRESHOLD_BYTES) -> None:
        self.threshold_bytes = threshold_bytes

    def select_path(self, expected_size: int) -> str:
        """Return ``http`` or ``large_file`` for the given expected byte size."""
        raise NotImplementedError
