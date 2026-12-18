"""progress_format: percent and byte labels shared by Verify and downloads."""

from __future__ import annotations

import threading
import time
from typing import Callable

# Seconds between periodic progress lines in the log.
PROGRESS_LOG_SECONDS = 60.0


def format_percent(done: int, total: int) -> str:
    """Return ``done / total`` as ``xx.xxx`` percent, rounded down.

    Rounding down keeps the value below ``100.000`` until every byte is
    counted. Integer math avoids float rounding at the third decimal.
    """
    if total <= 0:
        return "100.000"
    scaled = min(100_000, max(0, int(done)) * 100_000 // int(total))
    whole, fraction = divmod(scaled, 1_000)
    return f"{whole}.{fraction:03d}"


def format_bytes_pair(done: int, total: int) -> str:
    """Return ``done / total`` in one decimal (SI) unit chosen from ``total``.

    Both numbers share a unit so they can be compared at a glance.
    """
    total = max(0, int(total))
    done = min(max(0, int(done)), total)
    if total >= 1000**3:
        unit, divisor = "GB", 1000**3
    elif total >= 1000**2:
        unit, divisor = "MB", 1000**2
    else:
        unit, divisor = "KB", 1000
    return f"{done / divisor:.3f} {unit} / {total / divisor:.3f} {unit}"


def progress_fields(done: int, total: int, bytes_per_second: float) -> str:
    """Log fields such as ``percent=1.234 done=6.298 GB / 510.311 GB rate=19.0 MB/s``."""
    return (
        f"percent={format_percent(done, total)} "
        f"done={format_bytes_pair(done, total)} "
        f"rate={bytes_per_second / 1_000_000:.1f} MB/s"
    )


class ProgressLogTimer:
    """Say when a periodic progress line is due and the byte rate since the last.

    Thread-safe, so several hashing workers can share one timer.
    """

    def __init__(
        self,
        *,
        start_bytes: int = 0,
        interval_seconds: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interval = (
            PROGRESS_LOG_SECONDS if interval_seconds is None else float(interval_seconds)
        )
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._last_t = monotonic()
        self._last_bytes = int(start_bytes)

    def due(self, done_bytes: int) -> float | None:
        """Return bytes/second since the last line when a line is due, else None."""
        now = self._monotonic()
        with self._lock:
            elapsed = now - self._last_t
            if elapsed < self._interval:
                return None
            rate = max(0, int(done_bytes) - self._last_bytes) / elapsed if elapsed > 0 else 0.0
            self._last_t = now
            self._last_bytes = int(done_bytes)
            return rate
