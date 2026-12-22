"""update_model: re-inventory, reconcile, and fetch only gaps."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from hf_pull.application.build_work_queue import (
    build_work_queue as default_build_work_queue,
)
from hf_pull.application.create_model import (
    cancel_kwargs_for,
    default_transfer_claims,
)
from hf_pull.application.download_slot import (
    DownloadSlot,
    default_download_slot,
)
from hf_pull.application.inventory_repo import (
    inventory_repo as default_inventory_repo,
    model_inventory,
)
from hf_pull.application.reconcile_model import (
    reconcile_model as default_reconcile_model,
)
from hf_pull.application.run_model_download import (
    run_model_download as default_run_model_download,
)
from hf_pull.application.transfer_claims import (
    OperationCancelledError,
    ModelNotFoundError,
    TransferClaims,
)
from hf_pull.domain.model_repo import ModelRepo
from hf_pull.domain.work_item import WorkItem

_log = logging.getLogger("hf_pull.application.update_model")


def update_model(
    repo_id: str,
    *,
    store: Any,
    inventory: Callable[..., list[Any]] | None = None,
    reconcile: Callable[..., list[WorkItem]] | None = None,
    build_queue: Callable[..., list[WorkItem]] | None = None,
    run_download: Callable[..., None] | None = None,
    claims: TransferClaims | None = None,
    slot: DownloadSlot | None = None,
    background: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Refresh Hub inventory, reconcile against disk, and download only
    incomplete or missing files, including after a server or browser restart.

    Requires an existing library row (from create_model). Takes a download
    claim before checking membership so a concurrent delete cannot remove the
    model between those steps, keeps the claim through scheduling, and refuses
    to start when a delete claim is already held.
    """
    if store is None:
        raise TypeError("store is required")

    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")

    coordinator = claims if claims is not None else default_transfer_claims()
    inventory_fn = inventory if inventory is not None else default_inventory_repo
    reconcile_fn = reconcile if reconcile is not None else default_reconcile_model
    queue_fn = build_queue if build_queue is not None else default_build_work_queue
    download_fn = (
        run_download if run_download is not None else default_run_model_download
    )

    # Claim first, then membership under the claim. Checking membership before
    # the claim races with delete: delete can remove the model and release
    # between those steps, leaving update to inventory a stale row.
    _log.info("update claimed download repo=%s background=%s", normalized, background)
    coordinator.try_claim_download(normalized)

    try:
        if not store.has_model(normalized):
            raise ModelNotFoundError(f"No library row for {normalized!r}")
        hub_files = model_inventory(inventory_fn, normalized, store=store, **kwargs)
        reconciled = reconcile_fn(
            normalized, hub_files, store=store, **kwargs
        )
        queue = queue_fn(reconciled)
        _log.info(
            "update inventory ready repo=%s hub_files=%s queue=%s "
            "queue_bytes=%s",
            normalized,
            len(hub_files),
            len(queue),
            sum(int(item.file.expected_size) for item in queue),
        )
    except Exception:
        coordinator.release(normalized)
        _log.exception("update failed before download repo=%s", normalized)
        raise

    cancel_kwargs = cancel_kwargs_for(coordinator, normalized)

    download_slot = slot if slot is not None else default_download_slot()

    def _run() -> None:
        acquired = False
        try:
            download_slot.acquire(
                normalized,
                should_cancel=cancel_kwargs.get("should_cancel"),
            )
            acquired = True
            _log.info(
                "update download thread starting repo=%s queue=%s",
                normalized,
                len(queue),
            )
            download_fn(
                normalized,
                store=store,
                queue=queue,
                **cancel_kwargs,
                **kwargs,
            )
            _log.info("update download thread finished ok repo=%s", normalized)
        except OperationCancelledError:
            _log.info("update download cancelled by operator repo=%s", normalized)
        except Exception:
            _log.exception("update download thread failed repo=%s", normalized)
            raise
        finally:
            if acquired:
                download_slot.release(normalized)
            coordinator.release(normalized)
            _log.info("update released download claim repo=%s", normalized)

    if background:
        try:
            thread = threading.Thread(
                target=_run,
                name=f"hf-pull-update:{normalized}",
                daemon=True,
            )
            thread.start()
            _log.info(
                "update scheduled background download thread=%s repo=%s",
                thread.name,
                normalized,
            )
        except Exception:
            coordinator.release(normalized)
            _log.exception(
                "update failed to start background thread repo=%s",
                normalized,
            )
            raise
    else:
        _run()

    local_dir = store.model_dir(normalized)
    return {
        "repo": ModelRepo(repo_id=normalized, local_dir=local_dir),
        "queue": queue,
        "reconciled": reconciled,
    }
