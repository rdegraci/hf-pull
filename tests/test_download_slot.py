"""One model downloads at a time; the rest are queued and can be cancelled."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from hf_pull.application.create_model import create_model
from hf_pull.application.download_slot import DownloadSlot, default_download_slot
from hf_pull.application.list_models import list_models, model_activity
from hf_pull.application.transfer_claims import (
    OperationCancelledError,
    TransferClaims,
)
from hf_pull.application.update_model import update_model
from hf_pull.infrastructure.download_store import DownloadStore

A = "org/model-a"
B = "org/model-b"
C = "org/model-c"


def _wait_for(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        time.sleep(0.01)


# ---- DownloadSlot -------------------------------------------------------------


def test_slot_runs_one_at_a_time_in_arrival_order() -> None:
    slot = DownloadSlot()
    slot.acquire(A)
    order: list[str] = []

    def waiter(repo: str) -> None:
        slot.acquire(repo, poll_seconds=0.01)
        order.append(repo)
        slot.release(repo)

    tb = threading.Thread(target=waiter, args=(B,))
    tb.start()
    _wait_for(lambda: slot.is_queued(B))
    tc = threading.Thread(target=waiter, args=(C,))
    tc.start()
    _wait_for(lambda: slot.is_queued(C))

    assert slot.active_repo == A
    assert slot.queue_position(B) == 1 and slot.queue_position(C) == 2
    slot.release(A)
    tb.join(5)
    tc.join(5)
    assert order == [B, C]
    assert slot.active_repo is None


def test_cancel_while_queued_leaves_line_and_next_still_runs() -> None:
    slot = DownloadSlot()
    slot.acquire(A)
    cancel_b = threading.Event()
    outcome: dict[str, Any] = {}

    def waiter(repo: str, event: threading.Event | None) -> None:
        try:
            slot.acquire(
                repo,
                should_cancel=event.is_set if event else None,
                poll_seconds=0.01,
            )
            outcome[repo] = "ran"
            slot.release(repo)
        except OperationCancelledError:
            outcome[repo] = "cancelled"

    tb = threading.Thread(target=waiter, args=(B, cancel_b))
    tb.start()
    _wait_for(lambda: slot.is_queued(B))
    tc = threading.Thread(target=waiter, args=(C, None))
    tc.start()
    _wait_for(lambda: slot.is_queued(C))

    cancel_b.set()
    tb.join(5)
    assert outcome[B] == "cancelled"
    assert not slot.is_queued(B)
    assert slot.queue_position(C) == 1
    slot.release(A)
    tc.join(5)
    assert outcome[C] == "ran"


# ---- Create / Update ----------------------------------------------------------


class _GatedDownload:
    """Fake run_download: blocks each repo until its gate opens."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.gates: dict[str, threading.Event] = {}

    def gate(self, repo: str) -> threading.Event:
        return self.gates.setdefault(repo, threading.Event())

    def __call__(self, repo_id: str, **kwargs: Any) -> None:
        self.started.append(repo_id)
        self.gate(repo_id).wait(5)


@pytest.fixture
def store(tmp_path: Path) -> DownloadStore:
    return DownloadStore(tmp_path / "downloads")


def test_second_create_is_queued_shown_and_cancellable(
    store: DownloadStore,
) -> None:
    claims = TransferClaims()
    download = _GatedDownload()
    create_model(A, store=store, claims=claims, run_download=download)
    _wait_for(lambda: download.started == [A])
    create_model(B, store=store, claims=claims, run_download=download)
    _wait_for(lambda: default_download_slot().is_queued(B))

    rows = {row["repo_id"]: row for row in list_models(store=store, claims=claims)}
    assert rows[A]["activity"] == "download"
    assert rows[A]["size_label"].endswith(" downloading")
    assert rows[B]["activity"] == "queued"
    assert rows[B]["size_label"].endswith(" queued")

    claims.request_cancel(B)
    _wait_for(lambda: not claims.is_busy(B))
    assert model_activity(B, claims=claims) == "idle"
    assert B not in download.started

    download.gate(A).set()
    _wait_for(lambda: not claims.is_busy(A))
    assert default_download_slot().active_repo is None


def test_queued_create_starts_when_running_one_finishes(
    store: DownloadStore,
) -> None:
    claims = TransferClaims()
    download = _GatedDownload()
    create_model(A, store=store, claims=claims, run_download=download)
    _wait_for(lambda: download.started == [A])
    create_model(B, store=store, claims=claims, run_download=download)
    _wait_for(lambda: default_download_slot().is_queued(B))
    assert download.started == [A]

    download.gate(B).set()
    download.gate(A).set()
    _wait_for(lambda: download.started == [A, B])
    _wait_for(lambda: not claims.is_busy(B))


def test_update_waits_behind_running_create(store: DownloadStore) -> None:
    claims = TransferClaims()
    download = _GatedDownload()
    store.ensure_model(B)
    create_model(A, store=store, claims=claims, run_download=download)
    _wait_for(lambda: download.started == [A])

    update_model(
        B,
        store=store,
        claims=claims,
        inventory=lambda repo_id, **kw: [],
        reconcile=lambda repo_id, files, **kw: [],
        build_queue=lambda items: [],
        run_download=download,
    )
    _wait_for(lambda: default_download_slot().is_queued(B))
    assert model_activity(B, claims=claims) == "queued"

    download.gate(B).set()
    download.gate(A).set()
    _wait_for(lambda: download.started == [A, B])
    _wait_for(lambda: not claims.is_busy(B))
