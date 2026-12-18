"""watch_for_hang: sample on-disk growth and request terminate on stall."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from hf_pull.domain.hang_detector import HangDetector
from hf_pull.paths import DEFAULT_HANG_TIMEOUT_SECONDS

_DEFAULT_POLL_INTERVAL_SECONDS = 1.0


@dataclass(frozen=True)
class HangWatchResult:
    """Outcome of watching one transfer attempt for stalls or exit.

    ``hung`` is True only when the stall window elapsed with no staged-byte
    growth and terminate was requested. A worker that exits first is never
    reported as a hang — ``exit_code`` is set and ``hung`` is False.
    """

    hung: bool
    progress_bytes: int
    exit_code: int | None = None
    cancelled: bool = False


def _read_size(path: Path) -> int:
    try:
        if path.is_file():
            return int(path.stat().st_size)
    except OSError:
        return 0
    return 0


def _resolve_watch_path(path: Any) -> Path:
    if callable(path):
        return Path(path())
    return Path(path)


def _exit_result(
    *,
    path: Any,
    size_of: Callable[[Path], int],
    on_progress: Callable[[int], None] | None,
    exit_code: int,
) -> HangWatchResult:
    """Sample progress once and return a non-hang worker-exit outcome."""
    watch_path = _resolve_watch_path(path)
    progress_bytes = int(size_of(watch_path))
    if on_progress is not None:
        on_progress(progress_bytes)
    return HangWatchResult(
        hung=False,
        progress_bytes=progress_bytes,
        exit_code=int(exit_code),
    )


def watch_for_hang(
    *,
    path: Any,
    on_progress: Callable[[int], None] | None = None,
    request_terminate: Callable[[], None] | None = None,
    **kwargs: Any,
) -> HangWatchResult:
    """Sample on-disk byte growth during the current attempt, report progress,
    and request termination when HangDetector flags a stall.

    Keyword arguments
    -----------------
    stall_interval_seconds / hang_timeout_seconds:
        Progress window with no growth before a hang (default from operator
        config: ``DEFAULT_HANG_TIMEOUT_SECONDS``).
    poll_interval_seconds:
        Sleep between samples (default 1.0).
    poll_worker:
        Callable returning the worker exit code when finished, else ``None``.
        When the worker exits first, this function returns an exit result and
        does not treat the attempt as a hang.
    monotonic / sleep:
        Injected clock and sleep for tests (fake clock).
    size_of:
        Optional ``(Path) -> int`` size reader for tests.
    should_stop:
        Optional zero-arg callable; when it returns True the watch requests
        termination and returns a ``cancelled`` result (never a hang).
    """
    stall_interval = kwargs.pop("stall_interval_seconds", None)
    if stall_interval is None:
        stall_interval = kwargs.pop(
            "hang_timeout_seconds", DEFAULT_HANG_TIMEOUT_SECONDS
        )
    stall_interval = float(stall_interval)
    poll_interval = float(
        kwargs.pop("poll_interval_seconds", _DEFAULT_POLL_INTERVAL_SECONDS)
    )
    if poll_interval <= 0:
        raise ValueError("poll_interval_seconds must be > 0")

    monotonic: Callable[[], float] = kwargs.pop("monotonic", time.monotonic)
    sleep: Callable[[float], None] = kwargs.pop("sleep", time.sleep)
    poll_worker: Callable[[], int | None] | None = kwargs.pop("poll_worker", None)
    size_of: Callable[[Path], int] = kwargs.pop("size_of", _read_size)
    should_stop: Callable[[], bool] | None = kwargs.pop("should_stop", None)
    detector_factory = kwargs.pop("detector", None)

    if kwargs:
        unexpected = ", ".join(sorted(kwargs))
        raise TypeError(f"unexpected keyword arguments: {unexpected}")

    detector = (
        detector_factory(stall_interval)
        if detector_factory is not None
        else HangDetector(stall_interval)
    )

    progress_bytes = 0

    while True:
        if poll_worker is not None:
            exit_code = poll_worker()
            if exit_code is not None:
                return _exit_result(
                    path=path,
                    size_of=size_of,
                    on_progress=on_progress,
                    exit_code=int(exit_code),
                )

        if should_stop is not None and should_stop():
            if request_terminate is not None:
                request_terminate()
            return HangWatchResult(
                hung=False,
                progress_bytes=progress_bytes,
                exit_code=None,
                cancelled=True,
            )

        watch_path = _resolve_watch_path(path)
        progress_bytes = int(size_of(watch_path))
        now = float(monotonic())
        if on_progress is not None:
            on_progress(progress_bytes)

        # Incremental observe keeps O(1) state; no retained sample history.
        if detector.observe(now, progress_bytes):
            # Worker may have exited during resolve/sample/progress above.
            # Recheck before terminate so a clean exit is never a hang.
            if poll_worker is not None:
                exit_code = poll_worker()
                if exit_code is not None:
                    return _exit_result(
                        path=path,
                        size_of=size_of,
                        on_progress=on_progress,
                        exit_code=int(exit_code),
                    )
            if request_terminate is not None:
                request_terminate()
            return HangWatchResult(
                hung=True,
                progress_bytes=progress_bytes,
                exit_code=None,
            )

        sleep(poll_interval)
