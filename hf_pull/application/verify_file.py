"""verify_file: accept a file only after Verification succeeds."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hf_pull.domain.verification import Verification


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
    hash_verify = bool(kwargs.get("hash_verify", False))
    verification = Verification(hash_verify=hash_verify)
    return verification.verify(
        Path(path),
        expected_size=expected_size,
        digest=digest,
    )
