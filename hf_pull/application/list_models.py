"""list_models: persistent rows with on-disk size and activity state."""

from __future__ import annotations

from typing import Any

from hf_pull.application.create_model import default_transfer_claims
from hf_pull.application.download_slot import default_download_slot
from hf_pull.application.run_model_download import (
    get_download_state,
    is_download_active,
)
from hf_pull.application.transfer_claims import ClaimKind, TransferClaims
from hf_pull.application.verify_model import is_verify_active, verify_status
from hf_pull.infrastructure.volume_info import is_network_path

# Decimal (SI) units for Size-column labels: KB / MB / GB.
_KB = 1000
_MB = 1000**2
_GB = 1000**3

# Slow-case read rates for the Verify time estimate. The network rate is
# the 16 MB/s measured on the AFP NAS while a backup was running.
NETWORK_READ_BYTES_PER_SECOND = 15 * _MB
LOCAL_READ_BYTES_PER_SECOND = 1000 * _MB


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


def size_label_for(
    repo_id: str, size_bytes: int, *, active: bool, queued: bool = False
) -> str:
    """Idle: on-disk size. Queued: append `` queued``. Active: `` downloading``."""
    del repo_id  # reserved for callers that key labels by repo
    label = format_size_gb(size_bytes)
    if queued:
        return f"{label} queued"
    if active:
        return f"{label} downloading"
    return label


def format_duration(seconds: float) -> str:
    """Short human duration such as ``about 1 h 20 min``."""
    total = int(round(max(0.0, seconds)))
    if total < 60:
        return "under a minute"
    minutes = total // 60
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"about {hours} h {minutes} min"
    return f"about {minutes} min"


def verify_estimate_label(size_bytes: int, *, network: bool) -> str:
    """Upper-bound time to hash ``size_bytes`` once."""
    rate = NETWORK_READ_BYTES_PER_SECOND if network else LOCAL_READ_BYTES_PER_SECOND
    where = "network drive" if network else "local disk"
    return f"Up to {format_duration(size_bytes / rate)} on a {where}"


QUEUED = "queued"


def model_activity(
    repo_id: str, *, claims: TransferClaims | None, slot: Any = None
) -> str:
    """Return ``download``, ``queued``, ``verify``, ``delete``, or ``idle``.

    ``queued`` is a download claim still waiting for the download slot.
    """
    coordinator = claims if claims is not None else default_transfer_claims()
    kind = coordinator.claim_kind(repo_id)
    if kind is ClaimKind.DOWNLOAD:
        waiting = slot if slot is not None else default_download_slot()
        if waiting.is_queued(repo_id):
            return QUEUED
    if kind is not None:
        return kind.value
    if is_download_active(repo_id):
        return ClaimKind.DOWNLOAD.value
    if is_verify_active(repo_id):
        return ClaimKind.VERIFY.value
    return "idle"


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
    """Return persistent model rows with current on-disk size, active
    download state, current activity, and the last Verify label.

    ``with_verify_estimate=True`` adds file counts and a Verify time estimate
    for the confirm dialog (checks the mount table once per call).
    """
    store = kwargs.pop("store", None)
    if store is None:
        raise TypeError("store is required")
    claims = kwargs.pop("claims", None)
    slot = kwargs.pop("slot", None)
    with_estimate = bool(kwargs.pop("with_verify_estimate", False))
    detect_network = kwargs.pop("detect_network", is_network_path)
    del kwargs  # reserved for forward-compatible callers

    network = True
    if with_estimate:
        try:
            network = bool(detect_network(store.dest_dir))
        except Exception:  # noqa: BLE001 — estimate only
            network = True

    rows: list[dict[str, Any]] = []
    for repo_id in store.list_repo_ids():
        size_bytes = int(store.local_size(repo_id))
        file_count = 0
        usage = getattr(store, "local_usage", None)
        if with_estimate and callable(usage):
            file_count = int(usage(repo_id)[1])
        active = _model_is_active(repo_id, claims=claims)
        activity = model_activity(repo_id, claims=claims, slot=slot)
        state = get_download_state(repo_id, store=store)
        row: dict[str, Any] = {
            "repo_id": repo_id,
            "size_bytes": size_bytes,
            "size_label": size_label_for(
                repo_id, size_bytes, active=active, queued=activity == QUEUED
            ),
            "size_text": format_size_gb(size_bytes),
            "active": active,
            "downloading": active,
            "blocking_file": None if state is None else state.blocking_file,
            "activity": activity,
            "verify_label": verify_status(repo_id, store=store)["label"],
            "file_count": file_count,
        }
        if with_estimate:
            row["verify_estimate"] = verify_estimate_label(size_bytes, network=network)
        rows.append(row)
    return rows
