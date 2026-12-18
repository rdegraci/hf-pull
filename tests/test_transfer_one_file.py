"""transfer_one_file: hang terminate/reap, escalation, exit vs hang."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hf_pull.application.transfer_one_file import (
    TransferAttemptResult,
    TransferHungError,
    TransferWorkerFailedError,
    transfer_one_file,
)


class FakeClock:
    """Controllable monotonic clock for hang/reap tests."""

    def __init__(self, start: float = 0.0) -> None:
        self.t = float(start)

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += float(seconds)


class ControllableWorker:
    """Test double for an isolated transfer worker.

    ``exit_on_terminate`` / ``exit_on_kill`` control whether graceful terminate
    or force-kill confirms the process exit (escalation path).
    """

    def __init__(
        self,
        *,
        staged_path: Path,
        exit_on_terminate: bool = True,
        exit_on_kill: bool = True,
        terminate_exit_code: int = -15,
        kill_exit_code: int = -9,
    ) -> None:
        self.staged_path = Path(staged_path)
        self.exit_on_terminate = exit_on_terminate
        self.exit_on_kill = exit_on_kill
        self.terminate_exit_code = terminate_exit_code
        self.kill_exit_code = kill_exit_code
        self._code: int | None = None
        self.terminate_calls = 0
        self.kill_calls = 0
        self.wait_calls = 0

    def poll(self) -> int | None:
        return self._code

    def terminate(self) -> None:
        self.terminate_calls += 1
        if self.exit_on_terminate and self._code is None:
            self._code = self.terminate_exit_code

    def kill(self) -> None:
        self.kill_calls += 1
        if self.exit_on_kill and self._code is None:
            self._code = self.kill_exit_code

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.wait_calls += 1
        if self._code is None:
            raise TimeoutError("worker still running")
        return self._code

    def finish(self, code: int = 0) -> None:
        self._code = code


def test_transfer_complete_when_worker_exits_clean(
    tmp_path: Path,
) -> None:
    staged = tmp_path / "a.bin.part"
    staged.write_bytes(b"hello")
    clock = FakeClock()
    worker = ControllableWorker(staged_path=staged)
    worker.finish(0)
    progress: list[int] = []

    result = transfer_one_file(
        repo_id="org/model",
        relative_path="a.bin",
        transfer_path="http",
        destination=staged,
        worker=worker,
        on_progress=progress.append,
        stall_interval_seconds=30.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert isinstance(result, TransferAttemptResult)
    assert result.outcome == "complete"
    assert result.exit_code == 0
    assert result.retryable is False
    assert result.progress_bytes == 5
    assert worker.terminate_calls == 0
    assert worker.kill_calls == 0


def test_transfer_worker_nonzero_exit_is_not_hang(tmp_path: Path) -> None:
    staged = tmp_path / "a.bin.part"
    staged.write_bytes(b"x")
    clock = FakeClock()
    worker = ControllableWorker(staged_path=staged)
    worker.finish(7)

    with pytest.raises(TransferWorkerFailedError) as caught:
        transfer_one_file(
            repo_id="org/model",
            relative_path="a.bin",
            transfer_path="http",
            destination=staged,
            worker=worker,
            stall_interval_seconds=30.0,
            poll_interval_seconds=1.0,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

    err = caught.value
    assert err.retryable is True
    assert err.exit_code == 7
    assert worker.terminate_calls == 0


def test_transfer_hung_terminates_and_reaps_retryable(
    tmp_path: Path,
) -> None:
    staged = tmp_path / "a.bin.part"
    staged.write_bytes(b"abc")
    clock = FakeClock()
    worker = ControllableWorker(staged_path=staged, exit_on_terminate=True)

    with pytest.raises(TransferHungError) as caught:
        transfer_one_file(
            repo_id="org/model",
            relative_path="a.bin",
            transfer_path="http",
            destination=staged,
            worker=worker,
            stall_interval_seconds=2.0,
            poll_interval_seconds=1.0,
            terminate_grace_seconds=1.0,
            kill_grace_seconds=1.0,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

    err = caught.value
    assert err.retryable is True
    assert err.progress_bytes == 3
    assert worker.terminate_calls >= 1
    assert worker.kill_calls == 0
    assert worker.poll() == worker.terminate_exit_code


def test_transfer_hung_escalates_to_kill_when_terminate_ignored(
    tmp_path: Path,
) -> None:
    staged = tmp_path / "a.bin.part"
    staged.write_bytes(b"zz")
    clock = FakeClock()
    worker = ControllableWorker(
        staged_path=staged,
        exit_on_terminate=False,
        exit_on_kill=True,
    )

    result = transfer_one_file(
        repo_id="org/model",
        relative_path="a.bin",
        transfer_path="large_file",
        destination=staged,
        worker=worker,
        return_result=True,
        stall_interval_seconds=2.0,
        poll_interval_seconds=1.0,
        terminate_grace_seconds=1.0,
        kill_grace_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert result.outcome == "hung"
    assert result.retryable is True
    assert worker.terminate_calls >= 1
    assert worker.kill_calls >= 1
    assert result.exit_code == worker.kill_exit_code
    assert worker.poll() == worker.kill_exit_code


def test_transfer_confirmed_exit_after_hang_reap(tmp_path: Path) -> None:
    staged = tmp_path / "a.bin.part"
    sizes = {"n": 0}

    def size_of(path: Path) -> int:
        del path
        return sizes["n"]

    clock = FakeClock()
    worker = ControllableWorker(
        staged_path=staged,
        exit_on_terminate=True,
        terminate_exit_code=-15,
    )

    result = transfer_one_file(
        repo_id="org/model",
        relative_path="a.bin",
        transfer_path="http",
        destination=staged,
        worker=worker,
        return_result=True,
        size_of=size_of,
        stall_interval_seconds=1.0,
        poll_interval_seconds=1.0,
        terminate_grace_seconds=0.5,
        kill_grace_seconds=0.5,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert result.outcome == "hung"
    assert result.exit_code is not None
    assert worker.poll() is not None


def test_transfer_start_worker_injection(tmp_path: Path) -> None:
    staged = tmp_path / "a.bin.part"
    staged.write_bytes(b"ok")
    clock = FakeClock()
    started: dict[str, Any] = {}

    def start_worker(**kwargs: Any) -> ControllableWorker:
        started.update(kwargs)
        worker = ControllableWorker(staged_path=Path(kwargs["destination"]))
        worker.finish(0)
        return worker

    result = transfer_one_file(
        repo_id="org/model",
        relative_path="a.bin",
        transfer_path="http",
        destination=staged,
        start_worker=start_worker,
        expected_size=2,
        stall_interval_seconds=30.0,
        poll_interval_seconds=1.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )

    assert result.outcome == "complete"
    assert started["repo_id"] == "org/model"
    assert started["relative_path"] == "a.bin"
    assert started["expected_size"] == 2


def test_transfer_large_file_requires_worker_without_default(
    tmp_path: Path,
) -> None:
    with pytest.raises(TypeError, match="startable worker"):
        transfer_one_file(
            repo_id="org/model",
            relative_path="big.bin",
            transfer_path="large_file",
            destination=tmp_path / "big.bin.part",
        )
