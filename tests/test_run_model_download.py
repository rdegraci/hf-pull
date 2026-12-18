"""run_model_download: queue order, claims, retries, verify-before-publish."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hf_pull.application.run_model_download import (
    RetryExhaustedError,
    VerificationFailedError,
    get_download_state,
    is_download_active,
    load_download_state,
    publish_verified_file,
    reset_download_states,
    run_model_download,
    staged_path_for,
)
from hf_pull.application.transfer_claims import ModelBusyError
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.domain.work_item import WorkItem
from hf_pull.infrastructure.download_store import DownloadStore


@pytest.fixture(autouse=True)
def _clean_download_states() -> Any:
    reset_download_states()
    yield
    reset_download_states()


def _item(
    path: str,
    expected_size: int,
    status: FileStatus = FileStatus.MISSING,
    *,
    local_size: int = 0,
    digest: str | None = None,
) -> WorkItem:
    return WorkItem(
        file=RepoFile(path=path, expected_size=expected_size, digest=digest),
        status=status,
        local_size=local_size,
    )


def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met before timeout")


def test_call_ordering_largest_first_select_transfer_verify_publish(
    tmp_path: Path,
) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/order")
    model_dir = store.model_dir("org/order")
    calls: list[str] = []
    sleeps: list[float] = []

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del kwargs
        calls.append(f"select:{expected_size}")
        return "http" if expected_size < 1000 else "large_file"

    def transfer(
        *,
        repo_id: str,
        relative_path: str,
        transfer_path: str,
        destination: Path,
        expected_size: int,
        **kwargs: Any,
    ) -> None:
        del repo_id, transfer_path, kwargs
        calls.append(f"transfer:{relative_path}")
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"x" * expected_size)

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        calls.append(f"verify:{Path(path).name}")
        return Path(path).is_file() and Path(path).stat().st_size == expected_size

    queue = [
        _item("small.bin", 10),
        _item("large.bin", 1000),
        _item("medium.bin", 100),
    ]

    state = run_model_download(
        "org/order",
        store=store,
        queue=queue,
        max_retries=0,
        select_path=select_path,
        transfer=transfer,
        verify=verify,
        sleep=sleeps.append,
    )

    assert calls == [
        "select:1000",
        "transfer:large.bin",
        "verify:large.bin.part",
        "select:100",
        "transfer:medium.bin",
        "verify:medium.bin.part",
        "select:10",
        "transfer:small.bin",
        "verify:small.bin.part",
    ]
    assert sleeps == []
    assert not is_download_active("org/order")
    assert state.active is False
    for name in ("large.bin", "medium.bin", "small.bin"):
        final = model_dir / name
        assert final.is_file()
        assert not staged_path_for(final).exists()
        record = state.files[name]
        assert record.outcome == "complete"
        assert record.retry_count == 0
        assert record.transfer_path in {"http", "large_file"}


def test_live_progress_updates_during_transfer(tmp_path: Path) -> None:
    """Hang-watch on_progress must refresh the file record mid-attempt so the
    UI can show intermediate percents before the transfer returns."""
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/live")
    snapshots: list[int] = []

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def transfer(
        *,
        destination: Path,
        expected_size: int,
        on_progress: Any = None,
        **kwargs: Any,
    ) -> None:
        del kwargs
        for nbytes in (2, 5, 8, expected_size):
            if on_progress is not None:
                on_progress(nbytes)
            state = get_download_state("org/live", store=store)
            assert state is not None
            snapshots.append(int(state.files["a.bin"].progress_bytes))
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"x" * expected_size)

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        return Path(path).is_file() and Path(path).stat().st_size == expected_size

    run_model_download(
        "org/live",
        store=store,
        queue=[_item("a.bin", 10)],
        max_retries=0,
        select_path=select_path,
        transfer=transfer,
        verify=verify,
        sleep=lambda _s: None,
    )

    assert snapshots == [2, 5, 8, 10]
    final = get_download_state("org/live", store=store)
    assert final is not None
    assert final.files["a.bin"].progress_bytes == 10
    assert final.files["a.bin"].outcome == "complete"


def test_file_revision_is_passed_to_transfer(tmp_path: Path) -> None:
    """Inventory pins a commit SHA on each RepoFile; transfer must receive it
    instead of a mutable ref like ``main`` (HttpTransfer rejects those)."""
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/pinned")
    seen_revisions: list[str | None] = []
    pinned = "5f91d94bd9cd7190a9f3216ff93cd1dd95f2c7be"

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def transfer(
        *,
        repo_id: str,
        relative_path: str,
        transfer_path: str,
        destination: Path,
        expected_size: int,
        **kwargs: Any,
    ) -> None:
        del repo_id, relative_path, transfer_path
        seen_revisions.append(kwargs.get("revision"))
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"x" * expected_size)

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        return Path(path).is_file() and Path(path).stat().st_size == expected_size

    queue = [
        WorkItem(
            file=RepoFile(
                path="a.bin",
                expected_size=4,
                revision=pinned,
            ),
            status=FileStatus.MISSING,
            local_size=0,
        )
    ]

    run_model_download(
        "org/pinned",
        store=store,
        queue=queue,
        revision="main",
        max_retries=0,
        select_path=select_path,
        transfer=transfer,
        verify=verify,
        sleep=lambda _s: None,
    )

    assert seen_revisions == [pinned]


def test_reconciled_kwarg_is_dropped_before_transfer(tmp_path: Path) -> None:
    """update_model used to pass reconciled= into run_model_download; that
    leaked into transfer_one_file and raised TypeError after retries."""
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/reconciled")
    model_dir = store.model_dir("org/reconciled")
    seen_kwargs: list[dict[str, Any]] = []

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def transfer(
        *,
        repo_id: str,
        relative_path: str,
        transfer_path: str,
        destination: Path,
        expected_size: int,
        **kwargs: Any,
    ) -> None:
        del repo_id, relative_path, transfer_path
        seen_kwargs.append(dict(kwargs))
        if "reconciled" in kwargs:
            raise TypeError("unexpected keyword arguments: reconciled")
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"x" * expected_size)

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        return Path(path).is_file() and Path(path).stat().st_size == expected_size

    queue = [_item("a.bin", 8)]
    reconciled = [_item("a.bin", 8), _item("b.bin", 4)]

    state = run_model_download(
        "org/reconciled",
        store=store,
        queue=queue,
        reconciled=reconciled,
        max_retries=0,
        select_path=select_path,
        transfer=transfer,
        verify=verify,
        sleep=lambda _s: None,
    )

    assert state.files["a.bin"].outcome == "complete"
    assert (model_dir / "a.bin").is_file()
    assert seen_kwargs
    assert all("reconciled" not in kw for kw in seen_kwargs)


def test_duplicate_run_rejection(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/busy")
    gate = threading.Event()
    started = threading.Event()
    errors: list[BaseException] = []

    def transfer(**kwargs: Any) -> None:
        del kwargs
        started.set()
        assert gate.wait(timeout=2.0)

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def verify(**kwargs: Any) -> bool:
        del kwargs
        return True

    def publish(staged: Path, final_path: Path) -> None:
        Path(final_path).parent.mkdir(parents=True, exist_ok=True)
        Path(final_path).write_bytes(b"ok")

    queue = [_item("a.bin", 5)]

    def runner() -> None:
        try:
            run_model_download(
                "org/busy",
                store=store,
                queue=queue,
                max_retries=0,
                select_path=select_path,
                transfer=transfer,
                verify=verify,
                publish=publish,
                sleep=lambda _s: None,
            )
        except BaseException as exc:  # noqa: BLE001 — collect for assertion
            errors.append(exc)

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    _wait_until(started.is_set)
    assert is_download_active("org/busy")

    with pytest.raises(ModelBusyError):
        run_model_download(
            "org/busy",
            store=store,
            queue=queue,
            max_retries=0,
            select_path=select_path,
            transfer=transfer,
            verify=verify,
            publish=publish,
            sleep=lambda _s: None,
        )

    gate.set()
    thread.join(timeout=2.0)
    assert errors == []
    assert not is_download_active("org/busy")


def test_retry_exhaustion_surfaces_blocker_and_skips_smaller(
    tmp_path: Path,
) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/fail")
    attempts: list[str] = []
    sleeps: list[float] = []

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "large_file"

    def transfer(*, relative_path: str, **kwargs: Any) -> None:
        del kwargs
        attempts.append(relative_path)
        raise RuntimeError(f"stall:{relative_path}")

    def verify(**kwargs: Any) -> bool:
        del kwargs
        return True

    queue = [
        _item("small.bin", 10),
        _item("blocker.bin", 5000),
    ]

    with pytest.raises(RetryExhaustedError) as caught:
        run_model_download(
            "org/fail",
            store=store,
            queue=queue,
            max_retries=2,
            backoff_seconds=0.25,
            select_path=select_path,
            transfer=transfer,
            verify=verify,
            sleep=sleeps.append,
        )

    assert caught.value.blocking_file == "blocker.bin"
    assert caught.value.attempts == 3
    assert caught.value.max_retries == 2
    assert attempts == ["blocker.bin", "blocker.bin", "blocker.bin"]
    assert sleeps == [0.25, 0.25]
    assert "small.bin" not in attempts
    assert not is_download_active("org/fail")

    state = get_download_state("org/fail")
    assert state is not None
    assert state.active is False
    assert state.blocking_file == "blocker.bin"
    assert state.files["blocker.bin"].outcome == "failed"
    assert state.files["blocker.bin"].retry_count == 2
    assert "small.bin" not in state.files


def test_failed_verification_never_publishes_final(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/verify")
    model_dir = store.model_dir("org/verify")
    final = model_dir / "bad.bin"
    publish_calls: list[tuple[Path, Path]] = []

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def transfer(*, destination: Path, expected_size: int, **kwargs: Any) -> None:
        del kwargs
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        # Wrong size → verification must fail.
        Path(destination).write_bytes(b"x" * max(0, expected_size - 1))

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        return Path(path).is_file() and Path(path).stat().st_size == expected_size

    def publish(staged: Path, final_path: Path) -> None:
        publish_calls.append((Path(staged), Path(final_path)))
        publish_verified_file(staged, final_path)

    with pytest.raises(RetryExhaustedError) as caught:
        run_model_download(
            "org/verify",
            store=store,
            queue=[_item("bad.bin", 8)],
            max_retries=0,
            select_path=select_path,
            transfer=transfer,
            verify=verify,
            publish=publish,
            sleep=lambda _s: None,
        )

    assert isinstance(caught.value.cause, VerificationFailedError)
    assert publish_calls == []
    assert not final.exists()
    staged = staged_path_for(final)
    assert staged.is_file()
    assert staged.stat().st_size == 7


def test_retries_then_succeeds_and_clears_activity(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/retry-ok")
    model_dir = store.model_dir("org/retry-ok")
    tries = {"n": 0}
    sleeps: list[float] = []

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def transfer(*, destination: Path, expected_size: int, **kwargs: Any) -> None:
        del kwargs
        tries["n"] += 1
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        if tries["n"] < 3:
            raise RuntimeError("transient")
        Path(destination).write_bytes(b"y" * expected_size)

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        return Path(path).stat().st_size == expected_size

    run_model_download(
        "org/retry-ok",
        store=store,
        queue=[_item("ok.bin", 4)],
        max_retries=5,
        backoff_seconds=0.5,
        select_path=select_path,
        transfer=transfer,
        verify=verify,
        sleep=sleeps.append,
    )

    assert tries["n"] == 3
    assert sleeps == [0.5, 0.5]
    assert (model_dir / "ok.bin").read_bytes() == b"yyyy"
    assert not is_download_active("org/retry-ok")
    state = get_download_state("org/retry-ok")
    assert state is not None
    assert state.files["ok.bin"].outcome == "complete"
    assert state.files["ok.bin"].retry_count == 2


def test_restart_reloads_file_bookkeeping_not_activity(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/restart")
    tries = {"n": 0}

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "large_file"

    def transfer(*, destination: Path, expected_size: int, **kwargs: Any) -> None:
        del kwargs
        tries["n"] += 1
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        if tries["n"] < 3:
            # Leave partial progress on disk before failing.
            Path(destination).write_bytes(b"z" * 2)
            raise RuntimeError("transient")
        Path(destination).write_bytes(b"z" * expected_size)

    def verify(*, path: Path, expected_size: int, **kwargs: Any) -> bool:
        del kwargs
        return Path(path).is_file() and Path(path).stat().st_size == expected_size

    run_model_download(
        "org/restart",
        store=store,
        queue=[_item("a.bin", 8)],
        max_retries=5,
        backoff_seconds=0.01,
        select_path=select_path,
        transfer=transfer,
        verify=verify,
        sleep=lambda _s: None,
    )
    before = get_download_state("org/restart")
    assert before is not None
    assert before.active is False
    assert before.files["a.bin"].transfer_path == "large_file"
    assert before.files["a.bin"].progress_bytes == 8
    assert before.files["a.bin"].retry_count == 2
    assert before.files["a.bin"].outcome == "complete"
    assert not is_download_active("org/restart")

    # Simulate process restart: live claims and in-memory registry are gone.
    reset_download_states()
    assert get_download_state("org/restart") is None
    assert not is_download_active("org/restart")

    # Durable bookkeeping reloads; live activity does not.
    reloaded = load_download_state("org/restart", store)
    assert reloaded is not None
    assert reloaded.active is False
    assert not is_download_active("org/restart")
    record = reloaded.files["a.bin"]
    assert record.transfer_path == "large_file"
    assert record.progress_bytes == 8
    assert record.retry_count == 2
    assert record.outcome == "complete"

    via_get = get_download_state("org/restart", store=store)
    assert via_get is not None
    assert via_get.active is False
    assert via_get.files["a.bin"].outcome == "complete"


def test_logs_path_choice_without_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/log")
    # Session logging may set propagate=False; restore so caplog can observe.
    logging.getLogger("hf_pull").propagate = True

    def select_path(expected_size: int, **kwargs: Any) -> str:
        del expected_size, kwargs
        return "http"

    def transfer(*, destination: Path, expected_size: int, **kwargs: Any) -> None:
        assert "token" not in kwargs
        assert "hf_token" not in kwargs
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"a" * expected_size)

    def verify(**kwargs: Any) -> bool:
        del kwargs
        return True

    with caplog.at_level("INFO", logger="hf_pull"):
        run_model_download(
            "org/log",
            store=store,
            queue=[_item("a.bin", 1)],
            max_retries=0,
            select_path=select_path,
            transfer=transfer,
            verify=verify,
            sleep=lambda _s: None,
            hf_token="secret-token-value",
            token="also-secret",
        )

    joined = "\n".join(record.getMessage() for record in caplog.records)
    assert "transfer path selected" in joined
    assert "path=http" in joined
    assert "secret-token-value" not in joined
    assert "also-secret" not in joined


def test_requires_store() -> None:
    with pytest.raises(TypeError, match="store"):
        run_model_download("org/model")
