"""create_model: persist a library row and start download."""

from __future__ import annotations

import threading
from typing import Any, Callable

from hf_pull.application.run_model_download import (
    run_model_download as default_run_model_download,
)
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.domain.model_repo import ModelRepo

_DEFAULT_CLAIMS = TransferClaims()


def default_transfer_claims() -> TransferClaims:
    """Process-wide claims coordinator shared by create/update/delete."""
    return _DEFAULT_CLAIMS


def create_model(
    repo_id: str,
    *,
    store: Any,
    run_download: Callable[..., None] | None = None,
    claims: TransferClaims | None = None,
    background: bool = True,
    **kwargs: Any,
) -> ModelRepo:
    """Immediately persist a model library row for the Hub repo ID and start
    its download.

    Acquires the exclusive download claim for the normalized repo ID before
    any store mutation so a concurrent delete claim rejects Create before a
    folder or library row is written. Persistence still happens before any
    download work so a restart can see the row and resume via update_model.
    ``store`` must provide ``ensure_model(repo_id)`` (DownloadStore). Download
    work goes through ``run_download`` (defaults to :func:`run_model_download`)
    under that claim; the claim is released if persistence fails.
    """
    if store is None:
        raise TypeError("store is required")

    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")

    coordinator = claims if claims is not None else _DEFAULT_CLAIMS
    download_fn = (
        run_download if run_download is not None else default_run_model_download
    )

    # Claim first — before ensure_model — so a concurrent delete claim rejects
    # Create before any folder or library row is written.
    coordinator.try_claim_download(normalized)

    try:
        repo = store.ensure_model(normalized)
    except Exception:
        coordinator.release(normalized)
        raise

    if background:

        def _run() -> None:
            try:
                download_fn(repo.repo_id, store=store, **kwargs)
            finally:
                coordinator.release(repo.repo_id)

        try:
            thread = threading.Thread(
                target=_run,
                name=f"hf-pull-download:{repo.repo_id}",
                daemon=True,
            )
            thread.start()
        except Exception:
            coordinator.release(repo.repo_id)
            raise
    else:
        try:
            download_fn(repo.repo_id, store=store, **kwargs)
        finally:
            coordinator.release(repo.repo_id)

    return repo
