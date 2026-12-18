"""HangDetector + watch_for_hang: growth window, shrink, exit vs hang."""

from __future__ import annotations

from pathlib import Path

import pytest

from hf_pull.application.watch_for_hang import HangWatchResult, watch_for_hang
from hf_pull.domain.hang_detector import HangDetector


class FakeClock:
    """Controllable monotonic clock for hang-window tests."""

    def __init__(self, start: float = 0.0) -> None:
        self.t = float(start)

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += float(seconds)

    def advance(self, seconds: float) -> None:
        self.t += float(seconds)


def test_hang_detector_rejects_non_positive_interval() -> None:
    with pytest.raises(ValueError, match="stall_interval_seconds"):
        HangDetector(0)
    with pytest.raises(ValueError, match="stall_interval_seconds"):
        HangDetector(-1.0)


def test_hang_detector_not_hung_with_insufficient_samples() -> None:
    detector = HangDetector(10.0)
    assert detector.is_hung([]) is False
    assert detector.is_hung([(0.0, 0)]) is False


def test_hang_detector_resets_only_on_actual_growth() -> None:
    detector = HangDetector(5.0)
    # Flat size across the window → hung.
    assert detector.is_hung([(0.0, 100), (5.0, 100)]) is True
    # Growth inside the window → not hung.
    assert detector.is_hung([(0.0, 100), (3.0, 150), (5.0, 150)]) is False
    # Growth at the end resets the window.
    assert detector.is_hung([(0.0, 100), (5.0, 100), (6.0, 101)]) is False


def test_hang_detector_shrink_or_restart_is_not_growth() -> None:
    detector = HangDetector(10.0)
    # 100 → 0 (restart) must not reset the stall window.
    assert (
        detector.is_hung([(0.0, 100), (5.0, 0), (10.0, 0)]) is True
    )
    # After restart, real growth from the new baseline does reset the window.
    assert (
        detector.is_hung([(0.0, 100), (5.0, 0), (6.0, 10), (12.0, 10)]) is False
    )
    # Equal sizes after shrink still hang once the window elapses from restart growth.
    assert (
        detector.is_hung([(0.0, 100), (5.0, 0), (6.0, 10), (16.0, 10)]) is True
    )


def test_watch_reports_progress_and_times_out_on_stall(tmp_path: Path) -> None:
    staged = tmp_path / "file.part"
    staged.write_bytes(b"abc")
    clock = FakeClock()
    progress: list[int] = []
    terminate_calls = {"n": 0}

    def request_terminate() -> None:
        terminate_calls["n"] += 1

    result = watch_for_hang(
        path=staged,
        on_progress=progress.append,
        request_terminate=request_terminate,
        stall_interval_seconds=3.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        poll_worker=lambda: None,
    )

    assert isinstance(result, HangWatchResult)
    assert result.hung is True
    assert result.exit_code is None
    assert result.progress_bytes == 3
    assert progress  # reported at least once
    assert progress[-1] == 3
    assert terminate_calls["n"] == 1
    assert clock.t >= 3.0


def test_watch_growth_prevents_hang(tmp_path: Path) -> None:
    staged = tmp_path / "file.part"
    staged.write_bytes(b"x")
    clock = FakeClock()
    sizes = {0.0: 1, 1.0: 1, 2.0: 5, 3.0: 5}
    # After growth at t=2, stall window is 3s → hung only at t=5.
    exit_at = {"t": 4.5}

    def size_of(path: Path) -> int:
        del path
        # Snap to the last scheduled size at or before current clock.
        keys = [t for t in sizes if t <= clock.t]
        return sizes[max(keys)] if keys else 0

    def poll_worker() -> int | None:
        if clock.t >= exit_at["t"]:
            return 0
        return None

    result = watch_for_hang(
        path=staged,
        stall_interval_seconds=3.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        poll_worker=poll_worker,
        size_of=size_of,
    )

    assert result.hung is False
    assert result.exit_code == 0
    assert result.progress_bytes == 5


def test_watch_worker_exit_is_not_hang(tmp_path: Path) -> None:
    staged = tmp_path / "file.part"
    staged.write_bytes(b"done")
    clock = FakeClock()
    polls = {"n": 0}

    def poll_worker() -> int | None:
        polls["n"] += 1
        # Exit on first poll — before any hang window can elapse.
        return 0

    terminate_calls = {"n": 0}
    result = watch_for_hang(
        path=staged,
        request_terminate=lambda: terminate_calls.__setitem__(
            "n", terminate_calls["n"] + 1
        ),
        stall_interval_seconds=30.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        poll_worker=poll_worker,
    )

    assert result.hung is False
    assert result.exit_code == 0
    assert result.progress_bytes == 4
    assert terminate_calls["n"] == 0
    assert polls["n"] >= 1


def test_watch_shrink_does_not_count_as_growth(tmp_path: Path) -> None:
    staged = tmp_path / "file.part"
    clock = FakeClock()
    # Start large, then shrink (restart artifact), then stay flat.
    timeline: dict[float, int] = {0.0: 1000, 1.0: 10, 2.0: 10, 3.0: 10, 4.0: 10}

    def size_of(path: Path) -> int:
        del path
        keys = [t for t in timeline if t <= clock.t]
        return timeline[max(keys)]

    result = watch_for_hang(
        path=staged,
        stall_interval_seconds=3.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        poll_worker=lambda: None,
        size_of=size_of,
    )

    assert result.hung is True
    assert result.progress_bytes == 10


def test_watch_rejects_bad_poll_interval(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        watch_for_hang(
            path=tmp_path / "x",
            poll_interval_seconds=0,
            stall_interval_seconds=1.0,
            poll_worker=lambda: 0,
        )
