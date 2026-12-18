"""PathPolicy: threshold-based HTTP vs large-file path selection."""

from __future__ import annotations

from typing import Any

# Default ~45 GB leaves a safety margin under the Hub ~50 GB HTTP limit.
DEFAULT_SIZE_THRESHOLD_BYTES = 45_000_000_000

# Stable labels for detail status, logs, and transfer adapters.
TRANSFER_PATH_HTTP = "http"
TRANSFER_PATH_LARGE_FILE = "large_file"


def _require_whole_byte_threshold(value: Any) -> int:
    """Return a positive integer byte threshold; reject fractional counts.

    Whole floats such as ``1000.0`` are accepted as ``1000``. Fractional values
    such as ``1000.5`` raise ``ValueError`` so callers cannot silently truncate
    and disagree on routing.
    """
    # bool is a subclass of int; True/False must not become 1/0.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("threshold_bytes must be an integer")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(
                "threshold_bytes must be a whole number of bytes"
            )
        value = int(value)
    if value <= 0:
        raise ValueError("threshold_bytes must be > 0")
    return value


class PathPolicy:
    """Select Xet-disabled HTTP below the configured threshold and the
    large-file path at or above it. Default to approximately 45 GB to leave a
    margin below the Hub's roughly 50 GB HTTP limit.
    """

    def __init__(self, threshold_bytes: int = DEFAULT_SIZE_THRESHOLD_BYTES) -> None:
        self.threshold_bytes = _require_whole_byte_threshold(threshold_bytes)

    def select_path(self, expected_size: int) -> str:
        """Return ``http`` or ``large_file`` for the given expected byte size.

        Files strictly below the threshold use Xet-disabled HTTP. Files at or
        above the threshold use the large-file path.
        """
        if expected_size < self.threshold_bytes:
            return TRANSFER_PATH_HTTP
        return TRANSFER_PATH_LARGE_FILE
