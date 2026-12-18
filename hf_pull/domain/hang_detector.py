"""HangDetector: detect stalled on-disk size growth."""

from __future__ import annotations


class HangDetector:
    """Determine whether on-disk byte size has stopped growing for the
    configured progress window.

    State is incremental: only the previous staged size and the monotonic
    time of the last strict growth are retained. Shrinkage or a restarted
    staging artifact lowers the baseline without counting as growth, so the
    stall timer is not reset until real growth resumes.
    """

    def __init__(self, stall_interval_seconds: float) -> None:
        if stall_interval_seconds <= 0:
            raise ValueError("stall_interval_seconds must be > 0")
        self.stall_interval_seconds = float(stall_interval_seconds)
        self._last_size: int | None = None
        self._last_growth_t: float | None = None

    def reset(self) -> None:
        """Clear retained size and last-growth time (fresh attempt)."""
        self._last_size = None
        self._last_growth_t = None

    def observe(self, timestamp: float, on_disk_bytes: int) -> bool:
        """Record one observation; return True when the stall window elapsed.

        ``timestamp`` is a monotonic clock value; ``on_disk_bytes`` is the
        staged size at that instant. Per-call work and retained state are
        O(1).
        """
        t = float(timestamp)
        size = int(on_disk_bytes)

        if self._last_size is None or self._last_growth_t is None:
            self._last_size = size
            self._last_growth_t = t
            return False

        if size > self._last_size:
            self._last_growth_t = t
            self._last_size = size
        elif size < self._last_size:
            # Shrink / restart: lower baseline only; do not reset the window.
            self._last_size = size

        return (t - self._last_growth_t) >= self.stall_interval_seconds

    def is_hung(self, samples: list[tuple[float, int]]) -> bool:
        """Return True when size has not grown within the stall window.

        ``samples`` are ``(monotonic_timestamp, on_disk_bytes)`` observations
        in chronological order. Implemented via ``reset`` + ``observe`` so
        batch checks share the same O(1)-state rules as the live watcher.
        """
        self.reset()
        hung = False
        for raw_t, raw_size in samples:
            hung = self.observe(raw_t, raw_size)
        return hung
