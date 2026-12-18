"""Per-model transfer and delete claims so jobs never overlap on one folder."""

from __future__ import annotations

import threading
from enum import Enum


class ClaimKind(Enum):
    DOWNLOAD = "download"
    DELETE = "delete"


class TransferClaimError(Exception):
    """Base class for model folder claim conflicts."""


class ModelBusyError(TransferClaimError):
    """Raised when an active or scheduled transfer can write to the folder."""


class DeleteInProgressError(TransferClaimError):
    """Raised when a delete claim blocks starting an Update or Create download."""


class DeleteNotConfirmedError(TransferClaimError):
    """Raised when delete_model is called without confirmed=True."""


class ModelNotFoundError(LookupError):
    """Raised when a library row for the repo ID does not exist."""


class TransferClaims:
    """Coordinate exclusive download vs delete claims per repo ID.

    A download claim covers both scheduled (queued/background) and active
    transfers. A delete claim rejects new download work until release.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claims: dict[str, ClaimKind] = {}

    def is_busy(self, repo_id: str) -> bool:
        with self._lock:
            return repo_id in self._claims

    def claim_kind(self, repo_id: str) -> ClaimKind | None:
        with self._lock:
            return self._claims.get(repo_id)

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
            self._claims[repo_id] = ClaimKind.DOWNLOAD

    def try_claim_delete(self, repo_id: str) -> None:
        with self._lock:
            existing = self._claims.get(repo_id)
            if existing is ClaimKind.DOWNLOAD:
                raise ModelBusyError(
                    f"Cannot delete {repo_id!r}: active or scheduled transfer "
                    "can write to the model folder"
                )
            if existing is ClaimKind.DELETE:
                raise ModelBusyError(
                    f"Cannot delete {repo_id!r}: delete already in progress"
                )
            self._claims[repo_id] = ClaimKind.DELETE

    def release(self, repo_id: str) -> None:
        with self._lock:
            self._claims.pop(repo_id, None)
