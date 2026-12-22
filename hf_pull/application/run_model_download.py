"""run_model_download: process the queue one file at a time with retries."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from hf_pull.application.build_work_queue import (
    build_work_queue as default_build_work_queue,
)
from hf_pull.application.inventory_repo import model_inventory
from hf_pull.application.progress_format import ProgressLogTimer, progress_fields
from hf_pull.application.select_transfer_path import (
    select_path_kwargs,
    select_transfer_path as default_select_transfer_path,
)
from hf_pull.application.transfer_claims import (
    ModelBusyError,
    OperationCancelledError,
)
from hf_pull.application.transfer_one_file import (
    transfer_one_file as default_transfer_one_file,
)
from hf_pull.application.verify_file import verify_file as default_verify_file
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.model_repo import FileOutcome
from hf_pull.domain.work_item import WorkItem
from hf_pull.paths import DEFAULT_MAX_RETRIES

_STAGED_SUFFIX = ".part"
_DEFAULT_BACKOFF_SECONDS = 1.0

_logger = logging.getLogger("hf_pull")

_state_lock = threading.Lock()
_run_claims: set[str] = set()
_download_states: dict[str, ModelDownloadState] = {}


class RetryExhaustedError(RuntimeError):
    """Raised when a file fails after the initial attempt plus max_retries."""

    def __init__(
        self,
        repo_id: str,
        *,
        blocking_file: str,
        attempts: int,
        max_retries: int,
        cause: BaseException | None = None,
    ) -> None:
        self.repo_id = repo_id
        self.blocking_file = blocking_file
        self.attempts = attempts
        self.max_retries = max_retries
        self.cause = cause
        detail = f": {cause}" if cause is not None else ""
        super().__init__(
            f"Download stopped for {repo_id!r}: retries exhausted on "
            f"{blocking_file!r} after {attempts} attempt(s) "
            f"(max_retries={max_retries}){detail}"
        )


class VerificationFailedError(RuntimeError):
    """Raised when staged output fails verification and must not be published."""

    def __init__(self, relative_path: str, staged: Path) -> None:
        self.relative_path = relative_path
        self.staged = staged
        super().__init__(
            f"Verification failed for {relative_path!r}; "
            f"refusing to publish staged file {staged}"
        )


@dataclass
class FileAttemptState:
    """Durable per-file transfer bookkeeping for UI and logs.

    Written to the model library record independently of live run claims so a
    process restart can reload path choice, progress, retries, and outcome.
    """

    relative_path: str
    expected_size: int
    digest: str | None = None
    transfer_path: str | None = None
    progress_bytes: int = 0
    retry_count: int = 0
    outcome: str | None = None
    error: str | None = None


@dataclass
class ModelDownloadState:
    """Download state for one model.

    ``active`` is live activity only — never restored after a process restart.
    Per-file records are durable (via the download store) so detail views can
    show path choice, progress, retries, and outcome after a restart.
    """

    repo_id: str
    active: bool = False
    blocking_file: str | None = None
    files: dict[str, FileAttemptState] = field(default_factory=dict)


def get_download_state(
    repo_id: str, *, store: Any = None
) -> ModelDownloadState | None:
    """Return download state for ``repo_id``.

    Prefers the in-process registry. When missing and ``store`` is provided,
    reloads durable per-file bookkeeping without restoring live activity.
    """
    normalized = str(repo_id).strip()
    if not normalized:
        return None
    with _state_lock:
        state = _download_states.get(normalized)
        if state is not None:
            return _copy_state(state)
    if store is not None:
        return load_download_state(normalized, store)
    return None


def is_download_active(repo_id: str) -> bool:
    """Return True only while a runner holds a live claim for ``repo_id``."""
    with _state_lock:
        state = _download_states.get(repo_id)
        return bool(state is not None and state.active)


def reset_download_states() -> None:
    """Drop all in-process download state (tests / simulate process restart).

    Durable per-file bookkeeping on disk is left untouched.
    """
    with _state_lock:
        _run_claims.clear()
        _download_states.clear()


def load_download_state(repo_id: str, store: Any) -> ModelDownloadState | None:
    """Reload durable per-file bookkeeping for ``repo_id`` from ``store``.

    Live claims are never restored: the returned state always has
    ``active=False``. Returns ``None`` when the library has no row or no
    recorded file outcomes.
    """
    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")
    if store is None:
        raise TypeError("store is required")

    try:
        repo = store.get_model(normalized)
    except KeyError:
        return None

    files: dict[str, FileAttemptState] = {}
    for path, outcome in repo.file_outcomes.items():
        files[path] = _attempt_from_outcome(outcome)

    if not files:
        return None

    # Infer the last blocking file from a failed outcome when present.
    blocking_file: str | None = None
    for path, record in files.items():
        if record.outcome == "failed":
            blocking_file = path
            break

    state = ModelDownloadState(
        repo_id=normalized,
        active=False,
        blocking_file=blocking_file,
        files=files,
    )
    with _state_lock:
        existing = _download_states.get(normalized)
        if existing is not None and existing.active:
            # A live runner owns activity; merge durable records underneath.
            for path, record in files.items():
                if path not in existing.files:
                    existing.files[path] = record
            return _copy_state(existing)
        _download_states[normalized] = state
        return _copy_state(state)


def _attempt_from_outcome(outcome: FileOutcome) -> FileAttemptState:
    return FileAttemptState(
        relative_path=outcome.path,
        expected_size=int(outcome.expected_size),
        transfer_path=outcome.transfer_path,
        progress_bytes=int(outcome.progress_bytes),
        retry_count=int(outcome.retry_count),
        outcome=outcome.outcome,
        error=outcome.error,
    )


def _outcome_from_attempt(record: FileAttemptState) -> FileOutcome:
    return FileOutcome(
        path=record.relative_path,
        outcome=record.outcome,
        expected_size=int(record.expected_size),
        progress_bytes=int(record.progress_bytes),
        transfer_path=record.transfer_path,
        retry_count=int(record.retry_count),
        error=record.error,
    )


def _persist_file_record(store: Any, repo_id: str, record: FileAttemptState) -> None:
    """Write one file attempt record to the durable model library."""
    update = getattr(store, "update_file_outcome", None)
    if not callable(update):
        return
    try:
        update(repo_id, _outcome_from_attempt(record))
    except KeyError:
        # No library row yet — keep in-process bookkeeping only.
        return


def _copy_state(state: ModelDownloadState) -> ModelDownloadState:
    return ModelDownloadState(
        repo_id=state.repo_id,
        active=state.active,
        blocking_file=state.blocking_file,
        files={
            path: FileAttemptState(
                relative_path=record.relative_path,
                expected_size=record.expected_size,
                digest=record.digest,
                transfer_path=record.transfer_path,
                progress_bytes=record.progress_bytes,
                retry_count=record.retry_count,
                outcome=record.outcome,
                error=record.error,
            )
            for path, record in state.files.items()
        },
    )


def _claim_run(repo_id: str) -> None:
    with _state_lock:
        if repo_id in _run_claims:
            raise ModelBusyError(
                f"Cannot start download for {repo_id!r}: "
                "transfer already active or scheduled"
            )
        _run_claims.add(repo_id)
        state = _download_states.get(repo_id)
        if state is None:
            state = ModelDownloadState(repo_id=repo_id)
            _download_states[repo_id] = state
        state.active = True
        state.blocking_file = None


def _release_run(repo_id: str) -> None:
    """Clear live activity; durable per-file records remain on disk."""
    with _state_lock:
        _run_claims.discard(repo_id)
        state = _download_states.get(repo_id)
        if state is not None:
            state.active = False


def _update_file_record(
    repo_id: str, record: FileAttemptState, *, store: Any = None
) -> None:
    with _state_lock:
        state = _download_states.get(repo_id)
        if state is None:
            state = ModelDownloadState(repo_id=repo_id)
            _download_states[repo_id] = state
        state.files[record.relative_path] = record
    if store is not None:
        _persist_file_record(store, repo_id, record)


def _set_blocking_file(repo_id: str, relative_path: str | None) -> None:
    with _state_lock:
        state = _download_states.get(repo_id)
        if state is not None:
            state.blocking_file = relative_path


def staged_path_for(final_path: Path) -> Path:
    """Return the staged sibling path used before verification/publish."""
    final_path = Path(final_path)
    return final_path.with_name(final_path.name + _STAGED_SUFFIX)


def publish_verified_file(staged: Path, final_path: Path) -> None:
    """Atomically publish a verified staged file to its final library path."""
    staged = Path(staged)
    final_path = Path(final_path)
    if not staged.is_file():
        raise FileNotFoundError(f"missing staged file for publish: {staged}")
    final_path.parent.mkdir(parents=True, exist_ok=True)
    if staged.resolve() == final_path.resolve():
        return
    staged.replace(final_path)


def _progress_bytes(path: Path) -> int:
    try:
        if path.is_file():
            return int(path.stat().st_size)
    except OSError:
        return 0
    return 0


def _discard_rejected_final(
    model_dir: Path, relative_path: str, final_path: Path
) -> None:
    """Remove a rejected final file and its Hub local-dir metadata."""
    _logger.warning(
        "removing rejected final file before re-download file=%s path=%s",
        relative_path,
        final_path,
    )
    final_path.unlink(missing_ok=True)
    metadata = (
        model_dir / ".cache" / "huggingface" / "download" / f"{relative_path}.metadata"
    )
    metadata.unlink(missing_ok=True)


def _resolve_queue(
    repo_id: str,
    *,
    store: Any,
    queue: Sequence[WorkItem] | None,
    build_queue: Callable[..., list[WorkItem]],
    inventory: Callable[..., list[Any]] | None,
    reconcile: Callable[..., list[WorkItem]] | None,
    kwargs: dict[str, Any],
) -> list[WorkItem]:
    if queue is not None:
        return build_queue(list(queue))

    if inventory is None or reconcile is None:
        raise TypeError(
            "queue is required unless both inventory and reconcile callables "
            "are provided"
        )

    hub_files = model_inventory(inventory, repo_id, store=store, **kwargs)
    reconciled = reconcile(repo_id, hub_files, store=store, **kwargs)
    return build_queue(reconciled)


def run_model_download(repo_id: str, **kwargs: Any) -> ModelDownloadState:
    """Process the queue one file at a time without overlapping attempts,
    back off and retry failures within download.max_retries, and record each
    file's chosen path, progress, retry count, and outcome.

    Exactly one runner may claim a model at a time. Each file gets one initial
    attempt plus ``download.max_retries`` retries. Staged output is verified
    before it is published as the final library file. On retry exhaustion the
    blocking file is surfaced and smaller queued files are not started. Live
    activity is cleared when the run exits and is never restored after a
    process restart. Per-file path choice, progress, retries, and outcome are
    written to the download store so they survive a restart.
    """
    store = kwargs.pop("store", None)
    if store is None:
        raise TypeError("store is required")

    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")

    queue = kwargs.pop("queue", None)
    max_retries = int(kwargs.pop("max_retries", DEFAULT_MAX_RETRIES))
    if max_retries < 0:
        raise ValueError("download.max_retries must be >= 0")
    backoff_seconds = float(
        kwargs.pop("backoff_seconds", _DEFAULT_BACKOFF_SECONDS)
    )
    should_cancel: Callable[[], bool] | None = kwargs.pop("should_cancel", None)

    select_path = kwargs.pop("select_path", None) or default_select_transfer_path
    transfer = kwargs.pop("transfer", None) or default_transfer_one_file
    verify = kwargs.pop("verify", None) or default_verify_file
    build_queue = kwargs.pop("build_queue", None) or default_build_work_queue
    inventory = kwargs.pop("inventory", None)
    reconcile = kwargs.pop("reconcile", None)
    sleep_fn: Callable[[float], None] = kwargs.pop("sleep", time.sleep)
    publish = kwargs.pop("publish", None) or publish_verified_file

    # Drop non-transfer secrets / orchestration-only kwargs so nested
    # callables (transfer_one_file, select_transfer_path) never see them.
    kwargs.pop("hf_token", None)
    kwargs.pop("token", None)
    kwargs.pop("reconciled", None)

    _logger.info(
        "download run starting repo=%s max_retries=%s prebuilt_queue=%s",
        normalized,
        max_retries,
        queue is not None,
    )
    _claim_run(normalized)
    try:
        try:
            work = _resolve_queue(
                normalized,
                store=store,
                queue=queue,
                build_queue=build_queue,
                inventory=inventory,
                reconcile=reconcile,
                kwargs=kwargs,
            )
        except Exception:
            _logger.exception(
                "download queue resolution failed repo=%s",
                normalized,
            )
            raise

        total_bytes = sum(int(item.file.expected_size) for item in work)
        _logger.info(
            "download queue ready repo=%s files=%s bytes=%s largest=%s",
            normalized,
            len(work),
            total_bytes,
            work[0].file.path if work else None,
        )
        if not work:
            _logger.info(
                "download queue empty repo=%s — nothing to fetch",
                normalized,
            )

        model_dir = Path(store.model_dir(normalized))
        for index, item in enumerate(work, start=1):
            if should_cancel is not None and should_cancel():
                raise OperationCancelledError(
                    f"Download cancelled for {normalized!r} before {item.file.path!r}"
                )
            _logger.info(
                "download file begin repo=%s index=%s/%s file=%s "
                "status=%s expected_size=%s",
                normalized,
                index,
                len(work),
                item.file.path,
                getattr(item.status, "value", item.status),
                item.file.expected_size,
            )
            try:
                _process_work_item(
                    repo_id=normalized,
                    item=item,
                    model_dir=model_dir,
                    store=store,
                    max_retries=max_retries,
                    backoff_seconds=backoff_seconds,
                    should_cancel=should_cancel,
                    select_path=select_path,
                    transfer=transfer,
                    verify=verify,
                    sleep_fn=sleep_fn,
                    publish=publish,
                    kwargs=kwargs,
                )
            except OperationCancelledError:
                _logger.info(
                    "download cancelled repo=%s on file=%s index=%s/%s",
                    normalized,
                    item.file.path,
                    index,
                    len(work),
                )
                raise
            except Exception:
                _logger.exception(
                    "download stopped repo=%s on file=%s index=%s/%s",
                    normalized,
                    item.file.path,
                    index,
                    len(work),
                )
                raise
        _logger.info("download run finished ok repo=%s files=%s", normalized, len(work))
    finally:
        # Live activity must be cleared before callers observe the final state.
        _release_run(normalized)
        _logger.info("download run inactive repo=%s", normalized)

    return get_download_state(normalized, store=store) or ModelDownloadState(
        repo_id=normalized, active=False
    )


def _process_work_item(
    *,
    repo_id: str,
    item: WorkItem,
    model_dir: Path,
    store: Any,
    max_retries: int,
    backoff_seconds: float,
    should_cancel: Callable[[], bool] | None,
    select_path: Callable[..., str],
    transfer: Callable[..., Any],
    verify: Callable[..., bool],
    sleep_fn: Callable[[float], None],
    publish: Callable[[Path, Path], None],
    kwargs: dict[str, Any],
) -> None:
    relative_path = item.file.path
    expected_size = int(item.file.expected_size)
    digest = item.file.digest
    final_path = model_dir / relative_path
    staged = staged_path_for(final_path)

    local_size = item.local_size
    if item.status is FileStatus.INCOMPLETE and final_path.is_file():
        # A final file that failed its size or hash check must not be reused:
        # the Hub client would treat it as already downloaded.
        _discard_rejected_final(model_dir, relative_path, final_path)
        local_size = 0

    record = FileAttemptState(
        relative_path=relative_path,
        expected_size=expected_size,
        digest=digest,
        progress_bytes=local_size,
    )
    _update_file_record(repo_id, record, store=store)

    transfer_path = select_path(expected_size, **select_path_kwargs(kwargs))
    record.transfer_path = transfer_path
    _update_file_record(repo_id, record, store=store)
    _logger.info(
        "transfer path selected repo=%s file=%s path=%s expected_size=%s",
        repo_id,
        relative_path,
        transfer_path,
        expected_size,
    )

    max_attempts = 1 + max_retries
    last_error: BaseException | None = None
    timer = ProgressLogTimer(start_bytes=local_size)

    for attempt_index in range(max_attempts):
        record.retry_count = attempt_index
        _update_file_record(repo_id, record, store=store)
        try:
            # Prefer the inventory-pinned commit SHA on the work item so
            # HttpTransfer never sees a mutable ref like "main".
            transfer_kwargs = dict(kwargs)
            transfer_kwargs.pop("on_progress", None)
            if item.file.revision:
                transfer_kwargs["revision"] = item.file.revision
            if should_cancel is not None:
                transfer_kwargs["should_cancel"] = should_cancel

            def on_progress(nbytes: int) -> None:
                # Hang-watch samples feed the durable/UI progress record so
                # StatusPoller can show intermediate percents (20 %, 50 %, …)
                # instead of jumping from 0 % to 100 % when the attempt ends.
                n = max(0, int(nbytes))
                if expected_size > 0:
                    n = min(n, expected_size)
                rate = timer.due(max(n, record.progress_bytes))
                if rate is not None:
                    _logger.info(
                        "download progress repo=%s file=%s path=%s %s",
                        repo_id,
                        relative_path,
                        transfer_path,
                        progress_fields(
                            max(n, record.progress_bytes), expected_size, rate
                        ),
                    )
                if n <= record.progress_bytes:
                    return
                record.progress_bytes = n
                _update_file_record(repo_id, record, store=store)

            transfer(
                repo_id=repo_id,
                relative_path=relative_path,
                transfer_path=transfer_path,
                destination=staged,
                expected_size=expected_size,
                digest=digest,
                on_progress=on_progress,
                **transfer_kwargs,
            )
            record.progress_bytes = max(
                record.progress_bytes, _progress_bytes(staged)
            )
            _update_file_record(repo_id, record, store=store)

            ok = bool(
                verify(
                    path=staged,
                    expected_size=expected_size,
                    digest=digest,
                )
            )
            if not ok:
                raise VerificationFailedError(relative_path, staged)

            publish(staged, final_path)
            if final_path.is_file():
                record.progress_bytes = _progress_bytes(final_path)
            record.outcome = "complete"
            record.error = None
            _update_file_record(repo_id, record, store=store)
            _logger.info(
                "file complete repo=%s file=%s path=%s retries=%s",
                repo_id,
                relative_path,
                transfer_path,
                record.retry_count,
            )
            return
        except OperationCancelledError:
            record.progress_bytes = max(
                record.progress_bytes, _progress_bytes(staged)
            )
            record.error = "cancelled"
            _update_file_record(repo_id, record, store=store)
            raise
        except BaseException as exc:
            last_error = exc
            record.progress_bytes = max(
                record.progress_bytes, _progress_bytes(staged)
            )
            record.error = str(exc)
            _update_file_record(repo_id, record, store=store)
            _logger.warning(
                "transfer attempt failed repo=%s file=%s path=%s "
                "attempt=%s/%s error=%s",
                repo_id,
                relative_path,
                transfer_path,
                attempt_index + 1,
                max_attempts,
                exc,
            )
            if attempt_index + 1 >= max_attempts:
                break
            sleep_fn(backoff_seconds)
            if should_cancel is not None and should_cancel():
                record.error = "cancelled"
                _update_file_record(repo_id, record, store=store)
                raise OperationCancelledError(
                    f"Download cancelled for {repo_id!r} during {relative_path!r}"
                )

    record.outcome = "failed"
    _update_file_record(repo_id, record, store=store)
    _set_blocking_file(repo_id, relative_path)
    raise RetryExhaustedError(
        repo_id,
        blocking_file=relative_path,
        attempts=max_attempts,
        max_retries=max_retries,
        cause=last_error,
    )
