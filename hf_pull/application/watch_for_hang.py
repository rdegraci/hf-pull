"""watch_for_hang: sample on-disk growth and request terminate on stall."""

from __future__ import annotations

from typing import Any, Callable


def watch_for_hang(
    *,
    path: Any,
    on_progress: Callable[[int], None] | None = None,
    request_terminate: Callable[[], None] | None = None,
    **kwargs: Any,
) -> None:
    """Sample on-disk byte growth during the current attempt, report progress,
    and request termination when HangDetector flags a stall.
    """
    raise NotImplementedError
