"""delete_model: confirmed delete of folder and library record."""

from __future__ import annotations

from typing import Any

from hf_pull.application.create_model import default_transfer_claims
from hf_pull.application.transfer_claims import (
    DeleteNotConfirmedError,
    ModelNotFoundError,
    TransferClaims,
)


def delete_model(
    repo_id: str,
    *,
    store: Any,
    confirmed: bool = False,
    claims: TransferClaims | None = None,
    **kwargs: Any,
) -> None:
    """Handle a confirmed delete, ensure no active transfer is writing to the
    model folder, and remove the folder and its library record.

    Unconfirmed calls raise :class:`DeleteNotConfirmedError` and leave the
    library unchanged. While a download is active or scheduled for this model,
    deletion is rejected. A delete claim also blocks a simultaneous Update from
    starting mid-delete.
    """
    del kwargs  # reserved for forward-compatible callers
    if store is None:
        raise TypeError("store is required")
    if not confirmed:
        raise DeleteNotConfirmedError(
            "Delete requires confirmation; pass confirmed=True"
        )

    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")
    if not store.has_model(normalized):
        raise ModelNotFoundError(f"No library row for {normalized!r}")

    coordinator = claims if claims is not None else default_transfer_claims()
    coordinator.try_claim_delete(normalized)
    try:
        store.remove_model(normalized)
    finally:
        coordinator.release(normalized)
