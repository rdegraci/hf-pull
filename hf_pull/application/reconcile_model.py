"""reconcile_model: classify local files against Hub inventory."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from hf_pull.application.verify_file import verify_file as default_verify_file
from hf_pull.application.verify_results import failed_paths
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.domain.work_item import WorkItem

_log = logging.getLogger("hf_pull.application.reconcile_model")


def _as_repo_file(entry: Any) -> RepoFile:
    if isinstance(entry, RepoFile):
        return entry
    if isinstance(entry, Mapping):
        return RepoFile(
            path=str(entry["path"]),
            expected_size=int(entry["expected_size"]),
            digest=entry.get("digest"),
            resolve_url=entry.get("resolve_url"),
            revision=entry.get("revision"),
        )
    raise TypeError(
        f"inventory entries must be RepoFile or mapping, got {type(entry)!r}"
    )


def _inspect_flags(info: Mapping[str, Any]) -> tuple[bool, bool, int]:
    """Normalize DownloadStore.inspect_file output to presence flags and size."""
    present = bool(info.get("present", False))
    incomplete_artifact = bool(
        info.get("incomplete", info.get("incomplete_artifact", False))
    )
    size = int(info.get("size", info.get("bytes", 0)) or 0)
    return present, incomplete_artifact, size


def reconcile_model(
    repo_id: str,
    inventory: Sequence[Any],
    *,
    store: Any,
    verify: Callable[..., bool] | None = None,
    **kwargs: Any,
) -> list[WorkItem]:
    """Compare the inventory with the local model folder and classify every
    file as complete, incomplete, or missing, recognizing already verified
    files on later runs.

    ``store`` must provide ``model_dir(repo_id)`` and
    ``inspect_file(repo_id, relative_path)``. Inspect results should include
    ``present`` (final path exists), ``size`` (on-disk bytes), and
    ``incomplete`` / ``incomplete_artifact`` (staged partial present).

    Verification uses ``verify`` (defaults to :func:`verify_file`). A True
    result marks the file complete so later runs skip it. Failed size or
    digest checks, and staged partials, classify as incomplete. Absent files
    with no partial classify as missing. Files whose last Verify failed and
    that have not changed since classify as incomplete so Update replaces them.
    """
    del kwargs  # reserved for forward-compatible callers
    verify_fn = verify if verify is not None else default_verify_file
    model_dir = Path(store.model_dir(repo_id))
    rejected = failed_paths(store, repo_id)
    results: list[WorkItem] = []

    for entry in inventory:
        repo_file = _as_repo_file(entry)
        info = store.inspect_file(repo_id, repo_file.path)
        if not isinstance(info, Mapping):
            raise TypeError(
                "DownloadStore.inspect_file must return a mapping of "
                f"presence/size flags, got {type(info)!r}"
            )
        present, incomplete_artifact, local_size = _inspect_flags(info)

        verified = False
        if present and repo_file.path not in rejected:
            local_path = model_dir / repo_file.path
            verified = bool(
                verify_fn(
                    path=local_path,
                    expected_size=repo_file.expected_size,
                    digest=repo_file.digest,
                )
            )

        status = FileStatus.classify(
            present=present,
            incomplete_artifact=incomplete_artifact,
            verified=verified,
        )
        results.append(
            WorkItem(file=repo_file, status=status, local_size=local_size)
        )

    counts = {
        "complete": 0,
        "incomplete": 0,
        "missing": 0,
    }
    for item in results:
        key = getattr(item.status, "value", str(item.status))
        if key in counts:
            counts[key] += 1
    _log.info(
        "reconcile complete repo=%s files=%s complete=%s incomplete=%s "
        "missing=%s",
        repo_id,
        len(results),
        counts["complete"],
        counts["incomplete"],
        counts["missing"],
    )
    return results
