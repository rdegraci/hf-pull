"""Verification: final size (and optional digest) before marking complete."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

# Chunk size for streaming digest checks without loading the whole file.
_DIGEST_CHUNK_BYTES = 1024 * 1024

_DIGEST_RE = re.compile(r"^([A-Za-z0-9_+-]+):([0-9a-fA-F]+)$")


def _parse_digest(digest: str) -> tuple[str, str] | None:
    """Return ``(algorithm, hex_digest)`` for a Hub-style digest, else None."""
    match = _DIGEST_RE.match(digest.strip())
    if match is None:
        return None
    return match.group(1).lower(), match.group(2).lower()


def _stream_hexdigest(path: Path, algorithm: str) -> str | None:
    """Stream ``path`` through a hashlib algorithm; return lowercase hex or None.

    Variable-length (XOF) algorithms such as SHAKE require an explicit
    ``hexdigest(length)`` and are rejected unless explicitly supported.
    """
    try:
        hasher = hashlib.new(algorithm)
    except ValueError:
        return None
    # digest_size == 0 marks SHAKE / other XOFs; no-arg hexdigest would raise.
    if hasher.digest_size == 0:
        return None
    # Match size-check behavior: I/O failures reject the file, not raise.
    try:
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(_DIGEST_CHUNK_BYTES)
                if not chunk:
                    break
                hasher.update(chunk)
    except OSError:
        return None
    return hasher.hexdigest().lower()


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
        path = Path(path)
        if not path.is_file():
            return False

        try:
            actual_size = path.stat().st_size
        except OSError:
            return False

        if actual_size != expected_size:
            return False

        # None means "no digest available"; "" and other strings must be checked
        # when hash_verify is on (empty/malformed strings fail via _parse_digest).
        if not self.hash_verify or digest is None:
            return True

        parsed = _parse_digest(digest)
        if parsed is None:
            return False

        algorithm, expected_hex = parsed
        actual_hex = _stream_hexdigest(path, algorithm)
        if actual_hex is None:
            return False
        return actual_hex == expected_hex
