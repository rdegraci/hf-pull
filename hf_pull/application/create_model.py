"""create_model: persist a library row and start download."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Sequence

from hf_pull.application.build_work_queue import (
    build_work_queue as default_build_work_queue,
)
from hf_pull.application.download_slot import (
    DownloadSlot,
    default_download_slot,
)
from hf_pull.application.inventory_repo import (
    inventory_repo as default_inventory_repo,
)
from hf_pull.application.reconcile_model import (
    reconcile_model as default_reconcile_model,
)
from hf_pull.application.run_model_download import (
    run_model_download as default_run_model_download,
)
from hf_pull.application.transfer_claims import (
    OperationCancelledError,
    TransferClaims,
)
from hf_pull.domain.file_filter import parse_include
from hf_pull.domain.model_repo import ModelRepo
from hf_pull.domain.work_item import WorkItem

_DEFAULT_CLAIMS = TransferClaims()
_log = logging.getLogger("hf_pull.application.create_model")


def default_transfer_claims() -> TransferClaims:
    """Process-wide claims coordinator shared by create/update/delete."""
    return _DEFAULT_CLAIMS


def cancel_kwargs_for(coordinator: Any, repo_id: str) -> dict[str, Any]:
    """Return ``should_cancel`` for the claim's cancel event, when supported."""
    get_event = getattr(coordinator, "cancel_event", None)
    event = get_event(repo_id) if callable(get_event) else None
    if event is None:
        return {}
    return {"should_cancel": event.is_set}


def create_model(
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
    include: str | Sequence[str] | None = None,
    **kwargs: Any,
) -> ModelRepo:
    """Immediately persist a model library row for the Hub repo ID and start
    its download.

    ``include`` (optional) limits the model to Hub files matching those
    patterns, e.g. ``"Q8_0"`` or ``"*Q8_0*, *.json"``. When given it replaces
    the saved patterns; an empty value selects the whole repository again.

    Acquires the exclusive download claim for the normalized repo ID before
    any store mutation so a concurrent delete claim rejects Create before a
    folder or library row is written. Persistence still happens before any
    download work so a restart can see the row and resume via update_model.
    ``store`` must provide ``ensure_model(repo_id)`` (DownloadStore). Download
    work goes through ``run_download`` (defaults to :func:`run_model_download`)
    under that claim with default Hub inventory/reconcile when not injected;
    the claim is released if persistence fails or when the download finishes.
    """
    if store is None:
        raise TypeError("store is required")

    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")

    coordinator = claims if claims is not None else _DEFAULT_CLAIMS
    inventory_fn = inventory if inventory is not None else default_inventory_repo
    reconcile_fn = reconcile if reconcile is not None else default_reconcile_model
    queue_fn = build_queue if build_queue is not None else default_build_work_queue
    download_fn = (
        run_download if run_download is not None else default_run_model_download
    )

    # Claim first — before ensure_model — so a concurrent delete claim rejects
    # Create before any folder or library row is written.
    _log.info("create claimed download repo=%s background=%s", normalized, background)
    coordinator.try_claim_download(normalized)

    try:
        repo = store.ensure_model(normalized)
        if include is not None:
            repo = store.update_include(repo.repo_id, parse_include(include))
        _log.info(
            "create persisted library row repo=%s local_dir=%s include=%s",
            repo.repo_id,
            repo.local_dir,
            ",".join(getattr(repo, "include", ())) or "<all>",
        )
    except Exception:
        coordinator.release(normalized)
        _log.exception("create failed while persisting repo=%s", normalized)
        raise

    cancel_kwargs = cancel_kwargs_for(coordinator, repo.repo_id)

    download_slot = slot if slot is not None else default_download_slot()

    def _run() -> None:
        acquired = False
        try:
            download_slot.acquire(
                repo.repo_id,
                should_cancel=cancel_kwargs.get("should_cancel"),
            )
            acquired = True
            _log.info("create download thread starting repo=%s", repo.repo_id)
            download_fn(
                repo.repo_id,
                store=store,
                inventory=inventory_fn,
                reconcile=reconcile_fn,
                build_queue=queue_fn,
                **cancel_kwargs,
                **kwargs,
            )
            _log.info("create download thread finished ok repo=%s", repo.repo_id)
        except OperationCancelledError:
            _log.info("create download cancelled by operator repo=%s", repo.repo_id)
        except Exception:
            _log.exception("create download thread failed repo=%s", repo.repo_id)
            raise
        finally:
            if acquired:
                download_slot.release(repo.repo_id)
            coordinator.release(repo.repo_id)
            _log.info("create released download claim repo=%s", repo.repo_id)

    if background:
        try:
            thread = threading.Thread(
                target=_run,
                name=f"hf-pull-download:{repo.repo_id}",
                daemon=True,
            )
            thread.start()
            _log.info(
                "create scheduled background download thread=%s repo=%s",
                thread.name,
                repo.repo_id,
            )
        except Exception:
            coordinator.release(repo.repo_id)
            _log.exception(
                "create failed to start background thread repo=%s",
                repo.repo_id,
            )
            raise
    else:
        _run()

    return repo
