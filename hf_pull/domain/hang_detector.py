"""HangDetector: detect stalled on-disk size growth."""

from __future__ import annotations


class HangDetector:
    """Determine whether on-disk byte size has stopped growing for the
    configured progress window.

    The monotonic progress window resets only when staged bytes strictly
    increase relative to the last observed baseline. Shrinkage or a restarted
    staging artifact lowers the baseline without counting as growth, so the
    stall timer is not reset until real growth resumes.
    """

    def __init__(self, stall_interval_seconds: float) -> None:
        if stall_interval_seconds <= 0:
            raise ValueError("stall_interval_seconds must be > 0")
        self.stall_interval_seconds = float(stall_interval_seconds)

    def is_hung(self, samples: list[tuple[float, int]]) -> bool:
        """Return True when size has not grown within the stall window.

        ``samples`` are ``(monotonic_timestamp, on_disk_bytes)`` observations,
        processed in list order (callers should append chronologically).
        """
        if len(samples) < 2:
            return False

        last_size = int(samples[0][1])
        last_growth_t = float(samples[0][0])

        for raw_t, raw_size in samples[1:]:
            t = float(raw_t)
            size = int(raw_size)
            if size > last_size:
                last_growth_t = t
                last_size = size
            elif size < last_size:
                # Shrink / restart: lower baseline only; do not reset the window.
                last_size = size

        latest_t = float(samples[-1][0])
        return (latest_t - last_growth_t) >= self.stall_interval_seconds
