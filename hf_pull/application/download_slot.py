"""DownloadSlot: let one model download at a time; others wait in order."""

from __future__ import annotations

import logging
import threading
from typing import Callable

from hf_pull.application.transfer_claims import OperationCancelledError

_log = logging.getLogger("hf_pull.application.download_slot")

_DEFAULT_POLL_SECONDS = 0.25


class DownloadSlot:
    """A single process-wide download slot with a first-come waiting line.

    Models that cannot run yet are *queued*. A queued model stops waiting and
    raises :class:`OperationCancelledError` when its ``should_cancel`` returns
    True, so Cancel works before the download has started.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._active: str | None = None
        self._waiting: list[str] = []

    @property
    def active_repo(self) -> str | None:
        with self._cond:
            return self._active

    def is_queued(self, repo_id: str) -> bool:
        with self._cond:
            return repo_id in self._waiting

    def queue_position(self, repo_id: str) -> int | None:
        """1-based place in the waiting line, or ``None`` when not queued."""
        with self._cond:
            if repo_id not in self._waiting:
                return None
            return self._waiting.index(repo_id) + 1

    def acquire(
        self,
        repo_id: str,
        *,
        should_cancel: Callable[[], bool] | None = None,
        poll_seconds: float = _DEFAULT_POLL_SECONDS,
    ) -> None:
        """Block until ``repo_id`` holds the slot, or raise when cancelled."""
        with self._cond:
            if self._active is None and not self._waiting:
                self._active = repo_id
                _log.info("download slot acquired repo=%s waited=no", repo_id)
                return
            self._waiting.append(repo_id)
            _log.info(
                "download queued repo=%s position=%s active=%s",
                repo_id,
                len(self._waiting),
                self._active,
            )
            try:
                while not (self._active is None and self._waiting[0] == repo_id):
                    if should_cancel is not None and should_cancel():
                        _log.info("download cancelled while queued repo=%s", repo_id)
                        raise OperationCancelledError(
                            f"Download cancelled for {repo_id!r} while queued"
                        )
                    self._cond.wait(poll_seconds)
                self._active = repo_id
                _log.info("download slot acquired repo=%s waited=yes", repo_id)
            finally:
                self._waiting.remove(repo_id)
                self._cond.notify_all()

    def release(self, repo_id: str) -> None:
        with self._cond:
            if self._active == repo_id:
                self._active = None
                _log.info("download slot released repo=%s", repo_id)
                self._cond.notify_all()


_default_slot = DownloadSlot()


def default_download_slot() -> DownloadSlot:
    """Process-wide slot shared by Create and Update."""
    return _default_slot


def reset_download_slot() -> None:
    """Replace the process-wide slot (tests / simulate process restart)."""
    global _default_slot
    _default_slot = DownloadSlot()
