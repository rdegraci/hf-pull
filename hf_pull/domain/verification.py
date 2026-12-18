"""Verification: final size (and optional digest) before marking complete."""

from __future__ import annotations

from pathlib import Path


class Verification:
    """Require the expected final byte size before marking a file complete,
    with an optional digest check when a digest is available and hash
    verification is enabled.
    """

    def __init__(self, *, hash_verify: bool = False) -> None:
        self.hash_verify = hash_verify

    def verify(
        self,
        path: Path,
        *,
        expected_size: int,
        digest: str | None = None,
    ) -> bool:
        """Return True when the local file meets size (and optional digest)."""
        raise NotImplementedError
