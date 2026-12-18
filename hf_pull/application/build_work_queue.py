"""build_work_queue: largest-first queue of incomplete/missing files."""

from __future__ import annotations

from typing import Any, Sequence

from hf_pull.domain.work_item import WorkItem


def build_work_queue(
    reconciled: Sequence[WorkItem],
    **kwargs: Any,
) -> list[WorkItem]:
    """Exclude complete files and sort the remaining work strictly
    largest-first by expected byte size.

    Only incomplete and missing items are queued. Sort key is descending
    ``RepoFile.expected_size``, then ascending repository-relative path for a
    deterministic tie-break. Current on-disk ``local_size`` does not affect
    order.
    """
    del kwargs  # reserved for forward-compatible callers
    pending = [item for item in reconciled if item.needs_download]
    return sorted(pending, key=lambda item: item.queue_sort_key())
