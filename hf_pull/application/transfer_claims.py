"""Per-model transfer, verify, and delete claims so jobs never overlap on one folder."""

from __future__ import annotations

import threading
from enum import Enum


class ClaimKind(Enum):
    DOWNLOAD = "download"
    DELETE = "delete"
    VERIFY = "verify"


class TransferClaimError(Exception):
    """Base class for model folder claim conflicts."""


class ModelBusyError(TransferClaimError):
    """Raised when an active or scheduled transfer can write to the folder."""


class DeleteInProgressError(TransferClaimError):
    """Raised when a delete claim blocks starting an Update or Create download."""


class DeleteNotConfirmedError(TransferClaimError):
    """Raised when delete_model is called without confirmed=True."""


class NothingToCancelError(TransferClaimError):
    """Raised when Cancel is requested but no download or verify is running."""


class OperationCancelledError(Exception):
    """Raised inside a download or verify run after the operator cancels it."""


class ModelNotFoundError(LookupError):
    """Raised when a library row for the repo ID does not exist."""


class TransferClaims:
    """Coordinate exclusive download, verify, and delete claims per repo ID.

    A download claim covers both scheduled (queued/background) and active
    transfers. A delete claim rejects new download work until release. Each
    download or verify claim carries a cancel event that runs poll so the
    operator can stop them; the event is dropped on release.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claims: dict[str, ClaimKind] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    def is_busy(self, repo_id: str) -> bool:
        with self._lock:
            return repo_id in self._claims

    def claim_kind(self, repo_id: str) -> ClaimKind | None:
        with self._lock:
            return self._claims.get(repo_id)

    def _grant(self, repo_id: str, kind: ClaimKind) -> None:
        self._claims[repo_id] = kind
        if kind is ClaimKind.DELETE:
            self._cancel_events.pop(repo_id, None)
        else:
            self._cancel_events[repo_id] = threading.Event()

    def try_claim_download(self, repo_id: str) -> None:
        with self._lock:
            existing = self._claims.get(repo_id)
            if existing is ClaimKind.DELETE:
                raise DeleteInProgressError(
                    f"Cannot start download for {repo_id!r}: delete in progress"
                )
            if existing is ClaimKind.DOWNLOAD:
                raise ModelBusyError(
                    f"Cannot start download for {repo_id!r}: "
                    "transfer already active or scheduled"
                )
            if existing is ClaimKind.VERIFY:
                raise ModelBusyError(
                    f"Cannot start download for {repo_id!r}: verify in progress"
                )
            self._grant(repo_id, ClaimKind.DOWNLOAD)

    def try_claim_verify(self, repo_id: str) -> None:
        with self._lock:
            existing = self._claims.get(repo_id)
            if existing is ClaimKind.DELETE:
                raise ModelBusyError(
                    f"Cannot verify {repo_id!r}: delete in progress"
                )
            if existing is ClaimKind.DOWNLOAD:
                raise ModelBusyError(
                    f"Cannot verify {repo_id!r}: transfer already active or scheduled"
                )
            if existing is ClaimKind.VERIFY:
                raise ModelBusyError(
                    f"Cannot verify {repo_id!r}: verify already in progress"
                )
            self._grant(repo_id, ClaimKind.VERIFY)

    def try_claim_delete(self, repo_id: str) -> None:
        with self._lock:
            existing = self._claims.get(repo_id)
            if existing is ClaimKind.DOWNLOAD:
                raise ModelBusyError(
                    f"Cannot delete {repo_id!r}: active or scheduled transfer "
                    "can write to the model folder"
                )
            if existing is ClaimKind.VERIFY:
                raise ModelBusyError(
                    f"Cannot delete {repo_id!r}: verify in progress"
                )
            if existing is ClaimKind.DELETE:
                raise ModelBusyError(
                    f"Cannot delete {repo_id!r}: delete already in progress"
                )
            self._grant(repo_id, ClaimKind.DELETE)

    def cancel_event(self, repo_id: str) -> threading.Event | None:
        """Return the cancel event for the current download/verify claim."""
        with self._lock:
            return self._cancel_events.get(repo_id)

    def request_cancel(self, repo_id: str) -> ClaimKind:
        """Signal the running download or verify for ``repo_id`` to stop.

        Returns the kind of claim that was signalled. Raises
        :class:`NothingToCancelError` when no download or verify is running.
        """
        with self._lock:
            kind = self._claims.get(repo_id)
            event = self._cancel_events.get(repo_id)
            if kind not in (ClaimKind.DOWNLOAD, ClaimKind.VERIFY) or event is None:
                raise NothingToCancelError(
                    f"Nothing to cancel for {repo_id!r}: no download or verify is running"
                )
            event.set()
            return kind

    def is_cancel_requested(self, repo_id: str) -> bool:
        with self._lock:
            event = self._cancel_events.get(repo_id)
            return bool(event is not None and event.is_set())

    def release(self, repo_id: str) -> None:
        with self._lock:
            self._claims.pop(repo_id, None)
            self._cancel_events.pop(repo_id, None)
