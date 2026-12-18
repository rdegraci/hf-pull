"""verify_file: accept a file only after Verification succeeds."""

from __future__ import annotations

from typing import Any


def verify_file(
    *,
    path: Any,
    expected_size: int,
    digest: str | None = None,
    **kwargs: Any,
) -> bool:
    """Check the final local byte size and an optional digest using
    Verification before accepting a file as complete.
    """
    raise NotImplementedError
