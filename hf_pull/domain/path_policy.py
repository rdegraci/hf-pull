"""PathPolicy: threshold-based HTTP vs large-file path selection."""

from __future__ import annotations

# Default ~45 GB leaves a safety margin under the Hub ~50 GB HTTP limit.
DEFAULT_SIZE_THRESHOLD_BYTES = 45_000_000_000

# Stable labels for detail status, logs, and transfer adapters.
TRANSFER_PATH_HTTP = "http"
TRANSFER_PATH_LARGE_FILE = "large_file"


class PathPolicy:
    """Select Xet-disabled HTTP below the configured threshold and the
    large-file path at or above it. Default to approximately 45 GB to leave a
    margin below the Hub's roughly 50 GB HTTP limit.
    """

    def __init__(self, threshold_bytes: int = DEFAULT_SIZE_THRESHOLD_BYTES) -> None:
        if threshold_bytes <= 0:
            raise ValueError("threshold_bytes must be > 0")
        self.threshold_bytes = threshold_bytes

    def select_path(self, expected_size: int) -> str:
        """Return ``http`` or ``large_file`` for the given expected byte size.

        Files strictly below the threshold use Xet-disabled HTTP. Files at or
        above the threshold use the large-file path.
        """
        if expected_size < self.threshold_bytes:
            return TRANSFER_PATH_HTTP
        return TRANSFER_PATH_LARGE_FILE
