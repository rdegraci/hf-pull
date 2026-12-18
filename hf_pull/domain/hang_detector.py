"""HangDetector: detect stalled on-disk size growth."""

from __future__ import annotations


class HangDetector:
    """Determine whether on-disk byte size has stopped growing for the
    configured progress window.
    """

    def __init__(self, stall_interval_seconds: float) -> None:
        self.stall_interval_seconds = stall_interval_seconds

    def is_hung(self, samples: list[tuple[float, int]]) -> bool:
        """Return True when size has not grown within the stall window.

        ``samples`` are ``(monotonic_timestamp, on_disk_bytes)`` observations.
        """
        raise NotImplementedError
