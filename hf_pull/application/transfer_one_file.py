"""transfer_one_file: one isolated, terminable transfer attempt."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from hf_pull.application.transfer_claims import OperationCancelledError
from hf_pull.application.watch_for_hang import (
    HangWatchResult,
    watch_for_hang as default_watch_for_hang,
)
from hf_pull.paths import DEFAULT_HANG_TIMEOUT_SECONDS

_logger = logging.getLogger("hf_pull")

_DEFAULT_TERMINATE_GRACE_SECONDS = 5.0
_DEFAULT_KILL_GRACE_SECONDS = 2.0
_DEFAULT_POLL_INTERVAL_SECONDS = 1.0

# Forwarded into adapter start helpers; ignored when a worker is injected.
_ADAPTER_KEYS = frozenset(
    {
        "expected_size",
        "digest",
        "url",
        "revision",
        "token",
        "hf_token",
        "client",
        "store",
    }
)


class TransferAttemptError(RuntimeError):
    """Base class for a single-file transfer attempt failure."""

    retryable: bool = False


class TransferHungError(TransferAttemptError):
    """Worker stalled with no staged-byte growth; terminated for retry."""

    retryable = True

    def __init__(
        self,
        *,
        repo_id: str,
        relative_path: str,
        progress_bytes: int,
        stall_interval_seconds: float,
    ) -> None:
        self.repo_id = repo_id
        self.relative_path = relative_path
        self.progress_bytes = progress_bytes
        self.stall_interval_seconds = stall_interval_seconds
        super().__init__(
            f"Transfer hung for {repo_id!r}:{relative_path!r} "
            f"after {stall_interval_seconds}s with no size growth "
            f"(progress_bytes={progress_bytes}); worker terminated for retry"
        )


class TransferWorkerFailedError(TransferAttemptError):
    """Worker exited before hang detection with a non-zero status."""

    retryable = True

    def __init__(
        self,
        *,
        repo_id: str,
        relative_path: str,
        exit_code: int,
        progress_bytes: int,
        detail: str = "",
    ) -> None:
        self.repo_id = repo_id
        self.relative_path = relative_path
        self.exit_code = exit_code
        self.progress_bytes = progress_bytes
        self.detail = detail
        suffix = f": {detail}" if detail else ""
        super().__init__(
            f"Transfer worker failed for {repo_id!r}:{relative_path!r} "
            f"(exit {exit_code}, progress_bytes={progress_bytes}){suffix}"
        )


@dataclass(frozen=True)
class TransferAttemptResult:
    """Result of one isolated transfer attempt.

    ``outcome`` is ``complete`` on success, ``hung`` after a stall terminate+reap,
    or ``failed`` when the worker exits non-zero first. Hung and failed outcomes
    are retryable for the download runner.
    """

    outcome: str
    progress_bytes: int
    exit_code: int | None = None
    retryable: bool = False


class TransferWorker(Protocol):
    """Minimal handle for an isolated, terminable transfer worker."""

    def poll(self) -> int | None:
        """Return exit code when finished, else ``None``."""

    def terminate(self) -> None:
        """Request graceful termination."""

    def kill(self) -> None:
        """Force-kill the worker."""

    def wait(self, timeout: float | None = None) -> int:
        """Block until exit; return exit code."""


def _resolve_progress_path(worker: Any, destination: Path | None) -> Any:
    """Return a path or zero-arg callable for hang/progress watches."""
    if hasattr(type(worker), "staged_path"):
        return lambda: Path(worker.staged_path)
    staged = getattr(worker, "staged_path", None)
    if staged is not None:
        return Path(staged)
    if destination is not None:
        return Path(destination)
    raise TypeError(
        "worker must expose staged_path or destination must be provided"
    )


def _reap_worker(
    worker: TransferWorker,
    *,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
    terminate_grace_seconds: float,
    kill_grace_seconds: float,
) -> int | None:
    """Ensure terminate, escalate to kill if needed, and confirm exit."""
    if worker.poll() is not None:
        return worker.poll()

    worker.terminate()
    deadline = monotonic() + terminate_grace_seconds
    while worker.poll() is None and monotonic() < deadline:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(0.05, remaining))

    if worker.poll() is not None:
        return worker.poll()

    _logger.warning(
        "transfer worker did not exit after terminate; escalating to kill"
    )
    worker.kill()
    kill_deadline = monotonic() + kill_grace_seconds
    while worker.poll() is None and monotonic() < kill_deadline:
        remaining = kill_deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(0.05, remaining))

    code = worker.poll()
    if code is not None:
        return code
    try:
        return worker.wait(timeout=kill_grace_seconds)
    except Exception:  # noqa: BLE001 — confirm-exit best effort
        return worker.poll()


def _start_default_worker(
    *,
    repo_id: str,
    relative_path: str,
    transfer_path: str,
    destination: Path,
    kwargs: dict[str, Any],
) -> TransferWorker:
    """Start the default adapter worker for the selected transfer path."""
    revision = str(kwargs.get("revision", "main"))
    token = kwargs.get("token")
    if token is None:
        token = kwargs.get("hf_token")

    normalized = transfer_path.strip().lower()
    if normalized in {"http", "hf_hub", "hub_http"}:
        from hf_pull.infrastructure.http_transfer import HttpTransfer

        return HttpTransfer().start(
            repo_id=repo_id,
            remote_path=relative_path,
            destination=destination,
            revision=revision,
            token=token,
        )

    if normalized in {"large_file", "curl-range", "curl_range"}:
        from hf_pull.infrastructure.hub_client import build_resolve_url
        from hf_pull.infrastructure.http_transfer import require_immutable_commit
        from hf_pull.infrastructure.large_file_transfer import LargeFileTransfer

        url = kwargs.get("url") or build_resolve_url(
            repo_id,
            relative_path,
            revision=require_immutable_commit(revision),
            endpoint=os.environ.get("HF_ENDPOINT") or None,
        )
        expected_size = kwargs.get("expected_size")
        return LargeFileTransfer().start(
            url=str(url),
            destination=destination,
            expected_size=int(expected_size) if expected_size is not None else None,
            token=token,
        )

    raise TypeError(
        f"No default startable worker for transfer_path={transfer_path!r}; "
        "pass worker= or start_worker= for large-file / custom adapters"
    )


def transfer_one_file(
    *,
    repo_id: str,
    relative_path: str,
    transfer_path: str,
    **kwargs: Any,
) -> TransferAttemptResult:
    """Run exactly one file attempt through the selected adapter as an
    isolated, terminable process or operation.

    Starts (or accepts) one worker, watches staged-byte growth, and on stall
    terminates and reaps the worker before returning a retryable hung result.
    A worker that exits first is reported as an exit (complete or failed),
    never as a hang.

    Inject ``worker`` or ``start_worker`` for tests and custom adapters.
    ``http`` defaults to :class:`~hf_pull.infrastructure.http_transfer.HttpTransfer`.start;
    ``large_file`` defaults to
    :class:`~hf_pull.infrastructure.large_file_transfer.LargeFileTransfer`.start
    (curl range requests against the revision-pinned resolve URL).

    By default hung/failed attempts raise :class:`TransferHungError` /
    :class:`TransferWorkerFailedError` (retryable). Pass ``return_result=True``
    to receive a :class:`TransferAttemptResult` instead of raising.
    """
    destination_raw = kwargs.pop("destination", None)
    destination = Path(destination_raw) if destination_raw is not None else None

    stall_interval = kwargs.pop("stall_interval_seconds", None)
    if stall_interval is None:
        stall_interval = kwargs.pop(
            "hang_timeout_seconds", DEFAULT_HANG_TIMEOUT_SECONDS
        )
    stall_interval = float(stall_interval)
    poll_interval = float(
        kwargs.pop("poll_interval_seconds", _DEFAULT_POLL_INTERVAL_SECONDS)
    )
    terminate_grace = float(
        kwargs.pop("terminate_grace_seconds", _DEFAULT_TERMINATE_GRACE_SECONDS)
    )
    kill_grace = float(
        kwargs.pop("kill_grace_seconds", _DEFAULT_KILL_GRACE_SECONDS)
    )
    return_result = bool(kwargs.pop("return_result", False))

    monotonic: Callable[[], float] = kwargs.pop("monotonic", time.monotonic)
    sleep: Callable[[float], None] = kwargs.pop("sleep", time.sleep)
    watch = kwargs.pop("watch", None) or default_watch_for_hang
    on_progress: Callable[[int], None] | None = kwargs.pop("on_progress", None)
    size_of = kwargs.pop("size_of", None)
    should_cancel: Callable[[], bool] | None = kwargs.pop("should_cancel", None)

    worker: TransferWorker | None = kwargs.pop("worker", None)
    start_worker: Callable[..., TransferWorker] | None = kwargs.pop(
        "start_worker", None
    )

    # Absorb adapter/orchestration kwargs that are not hang-watch knobs.
    adapter_kwargs = {key: kwargs.pop(key) for key in list(kwargs) if key in _ADAPTER_KEYS}

    if kwargs:
        unexpected = ", ".join(sorted(kwargs))
        raise TypeError(f"unexpected keyword arguments: {unexpected}")

    if worker is None:
        if destination is None:
            raise TypeError("destination is required")
        if start_worker is not None:
            worker = start_worker(
                repo_id=repo_id,
                relative_path=relative_path,
                transfer_path=transfer_path,
                destination=destination,
                **adapter_kwargs,
            )
        else:
            worker = _start_default_worker(
                repo_id=repo_id,
                relative_path=relative_path,
                transfer_path=transfer_path,
                destination=destination,
                kwargs=adapter_kwargs,
            )

    progress_path = _resolve_progress_path(worker, destination)
    worker_progress = getattr(worker, "progress_size", None)
    if size_of is None and callable(worker_progress):
        size_of = lambda _path: int(worker_progress())  # noqa: E731

    def request_terminate() -> None:
        worker.terminate()

    watch_kwargs: dict[str, Any] = {
        "stall_interval_seconds": stall_interval,
        "poll_interval_seconds": poll_interval,
        "monotonic": monotonic,
        "sleep": sleep,
        "poll_worker": worker.poll,
    }
    if size_of is not None:
        watch_kwargs["size_of"] = size_of
    if should_cancel is not None:
        watch_kwargs["should_stop"] = should_cancel

    outcome: HangWatchResult = watch(
        path=progress_path,
        on_progress=on_progress,
        request_terminate=request_terminate,
        **watch_kwargs,
    )

    if getattr(outcome, "cancelled", False):
        exit_code = _reap_worker(
            worker,
            monotonic=monotonic,
            sleep=sleep,
            terminate_grace_seconds=terminate_grace,
            kill_grace_seconds=kill_grace,
        )
        _logger.info(
            "transfer cancelled repo=%s file=%s path=%s progress_bytes=%s "
            "exit_code=%s",
            repo_id,
            relative_path,
            transfer_path,
            outcome.progress_bytes,
            exit_code,
        )
        raise OperationCancelledError(
            f"Download cancelled for {repo_id!r} during {relative_path!r}"
        )

    if outcome.hung:
        exit_code = _reap_worker(
            worker,
            monotonic=monotonic,
            sleep=sleep,
            terminate_grace_seconds=terminate_grace,
            kill_grace_seconds=kill_grace,
        )
        result = TransferAttemptResult(
            outcome="hung",
            progress_bytes=outcome.progress_bytes,
            exit_code=exit_code,
            retryable=True,
        )
        _logger.warning(
            "transfer hung repo=%s file=%s path=%s progress_bytes=%s "
            "stall_interval=%s exit_code=%s",
            repo_id,
            relative_path,
            transfer_path,
            outcome.progress_bytes,
            stall_interval,
            exit_code,
        )
        if return_result:
            return result
        raise TransferHungError(
            repo_id=repo_id,
            relative_path=relative_path,
            progress_bytes=outcome.progress_bytes,
            stall_interval_seconds=stall_interval,
        )

    exit_code = (
        int(outcome.exit_code)
        if outcome.exit_code is not None
        else -1
    )
    if worker.poll() is None:
        try:
            worker.wait(timeout=kill_grace)
        except Exception:  # noqa: BLE001 — best-effort drain
            pass
        polled = worker.poll()
        if polled is not None:
            exit_code = int(polled)

    if exit_code != 0:
        detail = ""
        stderr_text = getattr(worker, "stderr_text", None)
        if callable(stderr_text):
            try:
                detail = str(stderr_text()).strip()
            except Exception:  # noqa: BLE001
                detail = ""
        result = TransferAttemptResult(
            outcome="failed",
            progress_bytes=outcome.progress_bytes,
            exit_code=exit_code,
            retryable=True,
        )
        if return_result:
            return result
        raise TransferWorkerFailedError(
            repo_id=repo_id,
            relative_path=relative_path,
            exit_code=exit_code,
            progress_bytes=outcome.progress_bytes,
            detail=detail,
        )

    return TransferAttemptResult(
        outcome="complete",
        progress_bytes=outcome.progress_bytes,
        exit_code=exit_code,
        retryable=False,
    )
