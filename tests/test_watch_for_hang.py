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


def test_hang_detector_observe_is_incremental() -> None:
    """Live path: one observation at a time; state is last size + last growth."""
    detector = HangDetector(5.0)
    assert detector.observe(0.0, 100) is False
    assert detector.observe(3.0, 100) is False
    assert detector.observe(5.0, 100) is True
    # Retained state stays bounded scalars (no sample history).
    assert detector._last_size == 100
    assert detector._last_growth_t == 0.0


def test_hang_detector_observe_growth_resets_window() -> None:
    detector = HangDetector(5.0)
    assert detector.observe(0.0, 100) is False
    assert detector.observe(3.0, 150) is False
    # Only 2s since growth at t=3 → not hung.
    assert detector.observe(5.0, 150) is False
    assert detector._last_growth_t == 3.0
    assert detector.observe(8.0, 150) is True


def test_hang_detector_observe_shrink_is_not_growth() -> None:
    detector = HangDetector(10.0)
    assert detector.observe(0.0, 100) is False
    assert detector.observe(5.0, 0) is False  # shrink; window from t=0
    assert detector.observe(10.0, 0) is True
    detector.reset()
    assert detector.observe(0.0, 100) is False
    assert detector.observe(5.0, 0) is False
    assert detector.observe(6.0, 10) is False  # real growth resets window
    assert detector.observe(12.0, 10) is False
    assert detector.observe(16.0, 10) is True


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


def test_watch_worker_exit_during_progress_at_deadline_is_not_hang(
    tmp_path: Path,
) -> None:
    """Worker exit during on_progress on the stall deadline is not a hang.

    The watcher samples and reports progress before the stall decision. If the
    worker finishes in that window, recheck must preserve the exit code and
    must not request termination.
    """
    staged = tmp_path / "file.part"
    staged.write_bytes(b"abc")
    clock = FakeClock()
    worker_exit: dict[str, int | None] = {"code": None}
    terminate_calls = {"n": 0}
    progress: list[int] = []

    def poll_worker() -> int | None:
        return worker_exit["code"]

    def on_progress(n: int) -> None:
        progress.append(n)
        # At the stall deadline (t=3), finish successfully before the hang
        # branch runs — previously this still requested terminate.
        if clock.t >= 3.0:
            worker_exit["code"] = 0

    def request_terminate() -> None:
        terminate_calls["n"] += 1

    result = watch_for_hang(
        path=staged,
        on_progress=on_progress,
        request_terminate=request_terminate,
        stall_interval_seconds=3.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        poll_worker=poll_worker,
    )

    assert result.hung is False
    assert result.exit_code == 0
    assert result.progress_bytes == 3
    assert terminate_calls["n"] == 0
    assert progress
    assert progress[-1] == 3
    assert clock.t >= 3.0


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


def test_watch_growing_transfer_keeps_detector_state_bounded(
    tmp_path: Path,
) -> None:
    """Healthy growth must not accumulate sample history or hang early."""
    staged = tmp_path / "file.part"
    clock = FakeClock()
    polls = {"n": 0}
    observed: list[tuple[float, int]] = []

    class TrackingDetector(HangDetector):
        def observe(self, timestamp: float, on_disk_bytes: int) -> bool:
            observed.append((float(timestamp), int(on_disk_bytes)))
            return super().observe(timestamp, on_disk_bytes)

    size = {"n": 0}

    def size_of(path: Path) -> int:
        del path
        size["n"] += 1
        return size["n"]

    def poll_worker() -> int | None:
        polls["n"] += 1
        # Many growing polls, then clean exit — never hang.
        if polls["n"] >= 50:
            return 0
        return None

    result = watch_for_hang(
        path=staged,
        stall_interval_seconds=30.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        poll_worker=poll_worker,
        size_of=size_of,
        detector=TrackingDetector,
    )

    assert result.hung is False
    assert result.exit_code == 0
    # One observe per sample poll before the exit poll (49), not a growing list
    # retained inside the watcher — TrackingDetector only keeps scalars.
    assert len(observed) == 49
    assert isinstance(result.progress_bytes, int)
    # Detector instance from the factory path ends with last size only.
    # Re-check via a fresh incremental detector that growth prevented hang.
    check = HangDetector(30.0)
    for t, b in observed:
        assert check.observe(t, b) is False
    assert check._last_size == observed[-1][1]
    assert check._last_growth_t == observed[-1][0]
