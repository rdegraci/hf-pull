"""get_model_detail: per-file status for the model detail page."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from typing import Any, Callable

from hf_pull.application.create_model import default_transfer_claims
from hf_pull.application.inventory_repo import (
    inventory_repo as default_inventory_repo,
    include_patterns,
    model_inventory,
)
from hf_pull.application.list_models import (
    format_size_gb,
    model_activity,
    model_usage,
    size_label_for,
)
from hf_pull.application.reconcile_model import (
    _as_repo_file,
    reconcile_model as default_reconcile_model,
)
from hf_pull.application.run_model_download import (
    get_download_state,
    is_download_active,
)
from hf_pull.application.select_transfer_path import (
    select_path_kwargs,
    select_transfer_path as default_select_transfer_path,
)
from hf_pull.application.transfer_claims import (
    ClaimKind,
    ModelNotFoundError,
    TransferClaims,
)
from hf_pull.application.verify_model import verify_status
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.path_policy import DEFAULT_SIZE_THRESHOLD_BYTES
from hf_pull.domain.work_item import WorkItem


def _progress_label(progress_bytes: int, expected_size: int) -> str:
    if expected_size <= 0:
        return "0 %"
    pct = min(100.0, (max(0, progress_bytes) / expected_size) * 100.0)
    if pct >= 100.0 or abs(pct - round(pct)) < 1e-9:
        return f"{int(round(pct))} %"
    # Keep one decimal when partial (matches StatusPoller examples).
    text = f"{pct:.1f}".rstrip("0").rstrip(".")
    return f"{text} %"


def _expected_size_label(expected_size: int) -> str:
    """Decimal GB to three places for the Expected size column."""
    return format_size_gb(expected_size)


def _fallback_transfer_path(expected_size: int, kwargs: dict[str, Any]) -> str:
    """Apply PathPolicy threshold when select_transfer_path is not yet wired."""
    threshold = int(
        kwargs.get(
            "size_threshold_bytes",
            kwargs.get("threshold_bytes", DEFAULT_SIZE_THRESHOLD_BYTES),
        )
    )
    return "http" if int(expected_size) < threshold else "large_file"


def _model_is_active(
    repo_id: str,
    *,
    claims: TransferClaims | None,
) -> bool:
    if is_download_active(repo_id):
        return True
    coordinator = claims if claims is not None else default_transfer_claims()
    return coordinator.claim_kind(repo_id) is ClaimKind.DOWNLOAD


def _file_rows_from_reconciled(
    repo_id: str,
    reconciled: list[WorkItem],
    *,
    store: Any,
    select_path: Callable[..., str],
    kwargs: dict[str, Any],
) -> list[dict[str, Any]]:
    state = get_download_state(repo_id, store=store)
    records = {} if state is None else state.files
    files: list[dict[str, Any]] = []
    for item in reconciled:
        path = item.file.path
        expected = int(item.file.expected_size)
        record = records.get(path)
        transfer_path = None if record is None else record.transfer_path
        if transfer_path is None and item.status.needs_download:
            try:
                transfer_path = select_path(
                    expected, **select_path_kwargs(kwargs)
                )
            except NotImplementedError:
                transfer_path = _fallback_transfer_path(expected, kwargs)
        if transfer_path is None:
            transfer_path = ""
        elif not transfer_path and item.status.needs_download:
            transfer_path = _fallback_transfer_path(expected, kwargs)

        if record is not None:
            progress_bytes = int(record.progress_bytes)
            retry_count = int(record.retry_count)
        else:
            progress_bytes = int(item.local_size)
            retry_count = 0
            if item.status is FileStatus.COMPLETE:
                progress_bytes = expected

        # Prefer live on-disk bytes when the runner has not recorded progress.
        if progress_bytes <= 0:
            info = store.inspect_file(repo_id, path)
            progress_bytes = int(info.get("size", 0) or 0)

        # Classification always comes from live reconcile (Hub + disk).
        # Runner attempt outcomes stay separate for progress/retries only.
        status_value = item.status.value

        files.append(
            {
                "path": path,
                "expected_size": expected,
                "expected_size_label": _expected_size_label(expected),
                "status": status_value,
                "transfer_path": transfer_path,
                "progress_bytes": progress_bytes,
                "progress_label": _progress_label(progress_bytes, expected),
                "retry_count": retry_count,
            }
        )
    return files


_items_lock = threading.Lock()
_verify_items: dict[tuple[str, str], list[WorkItem]] = {}


def reset_verify_items() -> None:
    """Forget per-file rows remembered during Verify (tests / restart)."""
    with _items_lock:
        _verify_items.clear()


def _items_from_sizes(store: Any, repo_id: str, hub_files: list[Any]) -> list[WorkItem]:
    """Classify files from one ``lstat`` each instead of a full reconcile.

    Used while Verify runs: a full reconcile makes thousands of metadata
    calls, which on a network drive queue behind Verify's reads. A file of
    the expected size is shown complete; the Verify column has the hash result.
    """
    model_dir = Path(store.model_dir(repo_id))
    items: list[WorkItem] = []
    for entry in hub_files:
        repo_file = _as_repo_file(entry)
        relative = Path(repo_file.path)
        try:
            if relative.is_absolute() or ".." in relative.parts:
                raise FileNotFoundError(repo_file.path)
            info = os.lstat(model_dir / relative)
        except OSError:
            items.append(WorkItem(file=repo_file, status=FileStatus.MISSING, local_size=0))
            continue
        size = int(info.st_size) if stat.S_ISREG(info.st_mode) else 0
        status = (
            FileStatus.COMPLETE
            if size == int(repo_file.expected_size)
            else FileStatus.INCOMPLETE
        )
        items.append(WorkItem(file=repo_file, status=status, local_size=size))
    return items


def get_model_detail(repo_id: str, **kwargs: Any) -> dict[str, Any]:
    """Return model details and per-file path, expected size, classification,
    selected transfer path, progress, and retry count.
    """
    store = kwargs.pop("store", None)
    if store is None:
        raise TypeError("store is required")

    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")
    if not store.has_model(normalized):
        raise ModelNotFoundError(f"No library row for {normalized!r}")

    claims = kwargs.pop("claims", None)
    inventory = kwargs.pop("inventory", None)
    reconcile = kwargs.pop("reconcile", None)
    select_path = kwargs.pop("select_path", None) or default_select_transfer_path
    inventory_fn = inventory if inventory is not None else default_inventory_repo
    reconcile_fn = reconcile if reconcile is not None else default_reconcile_model

    activity = model_activity(normalized, claims=claims)
    key = (str(getattr(store, "dest_dir", "")), normalized)
    if activity == ClaimKind.VERIFY.value:
        with _items_lock:
            reconciled = _verify_items.get(key)
        if reconciled is None:
            hub_files = model_inventory(inventory_fn, normalized, store=store, **kwargs)
            reconciled = _items_from_sizes(store, normalized, hub_files)
            with _items_lock:
                _verify_items[key] = reconciled
    else:
        with _items_lock:
            _verify_items.pop(key, None)
        hub_files = model_inventory(inventory_fn, normalized, store=store, **kwargs)
        reconciled = reconcile_fn(normalized, hub_files, store=store, **kwargs)
    files = _file_rows_from_reconciled(
        normalized,
        reconciled,
        store=store,
        select_path=select_path,
        kwargs=kwargs,
    )
    verify = verify_status(normalized, store=store)
    for row in files:
        row["verify_label"] = verify["files"].get(row["path"], "")

    active = _model_is_active(normalized, claims=claims)
    state = get_download_state(normalized, store=store)
    size_bytes, _ = model_usage(store, normalized, activity=activity)
    return {
        "repo_id": normalized,
        "size_bytes": size_bytes,
        "size_label": size_label_for(
            normalized, size_bytes, active=active, queued=activity == "queued"
        ),
        "active": active,
        "downloading": active,
        "blocking_file": None if state is None else state.blocking_file,
        "activity": activity,
        "verify_label": verify["label"],
        "include": include_patterns(store, normalized),
        "files": files,
    }
