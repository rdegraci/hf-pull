"""build_work_queue: largest-first queue of incomplete/missing files."""

from __future__ import annotations

from typing import Any


def build_work_queue(reconciled: list[Any], **kwargs: Any) -> list[Any]:
    """Exclude complete files and sort the remaining work strictly
    largest-first by expected byte size.
    """
    raise NotImplementedError
