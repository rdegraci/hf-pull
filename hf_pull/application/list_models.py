"""list_models: persistent rows with on-disk size and activity state."""

from __future__ import annotations

from typing import Any

from hf_pull.application.create_model import default_transfer_claims
from hf_pull.application.run_model_download import (
    get_download_state,
    is_download_active,
)
from hf_pull.application.transfer_claims import ClaimKind, TransferClaims

# Decimal (SI) units for Size-column labels: KB / MB / GB.
_KB = 1000
_MB = 1000**2
_GB = 1000**3


def format_size_gb(size_bytes: int) -> str:
    """Format on-disk bytes for the Size column.

    Uses decimal (SI) units: ``KB`` below 1 MB, ``MB`` below 1 GB, else ``GB``.
    Values are shown to three decimal places (e.g. ``512.000 KB``).
    """
    n = max(0, int(size_bytes))
    if n < _MB:
        return f"{n / _KB:.3f} KB"
    if n < _GB:
        return f"{n / _MB:.3f} MB"
    return f"{n / _GB:.3f} GB"


def size_label_for(repo_id: str, size_bytes: int, *, active: bool) -> str:
    """Idle: on-disk size. Active: append `` downloading``."""
    del repo_id  # reserved for callers that key labels by repo
    label = format_size_gb(size_bytes)
    if active:
        return f"{label} downloading"
    return label


def _model_is_active(
    repo_id: str,
    *,
    claims: TransferClaims | None,
) -> bool:
    if is_download_active(repo_id):
        return True
    coordinator = claims if claims is not None else default_transfer_claims()
    return coordinator.claim_kind(repo_id) is ClaimKind.DOWNLOAD


def list_models(**kwargs: Any) -> list[dict[str, Any]]:
    """Return persistent model rows with current on-disk size and active
    download state.
    """
    store = kwargs.pop("store", None)
    if store is None:
        raise TypeError("store is required")
    claims = kwargs.pop("claims", None)
    del kwargs  # reserved for forward-compatible callers

    rows: list[dict[str, Any]] = []
    for repo_id in store.list_repo_ids():
        size_bytes = int(store.local_size(repo_id))
        active = _model_is_active(repo_id, claims=claims)
        state = get_download_state(repo_id, store=store)
        rows.append(
            {
                "repo_id": repo_id,
                "size_bytes": size_bytes,
                "size_label": size_label_for(repo_id, size_bytes, active=active),
                "active": active,
                "downloading": active,
                "blocking_file": None if state is None else state.blocking_file,
            }
        )
    return rows
