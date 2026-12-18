"""Verification: final size (and optional digest) before marking complete."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Callable

# Chunk size for streaming digest checks without loading the whole file.
_DIGEST_CHUNK_BYTES = 1024 * 1024

_DIGEST_RE = re.compile(r"^([A-Za-z0-9_+-]+):([0-9a-fA-F]+)$")


def _parse_digest(digest: str) -> tuple[str, str] | None:
    """Return ``(algorithm, hex_digest)`` for a Hub-style digest, else None."""
    match = _DIGEST_RE.match(digest.strip())
    if match is None:
        return None
    return match.group(1).lower(), match.group(2).lower()


GIT_SHA1 = "gitsha1"
SHA256 = "sha256"
_HEX_LENGTHS = {SHA256: 64, GIT_SHA1: 40}


class DigestCancelledError(Exception):
    """Raised by :func:`hash_file` when ``should_stop`` asks it to stop."""


def parse_supported_digest(digest: str | None) -> tuple[str, str] | None:
    """Return ``(algorithm, hex)`` for ``sha256:`` / ``gitsha1:`` digests."""
    if not digest:
        return None
    parsed = _parse_digest(str(digest))
    if parsed is None:
        return None
    algorithm, hex_digest = parsed
    if _HEX_LENGTHS.get(algorithm) != len(hex_digest):
        return None
    return algorithm, hex_digest


def _new_hasher(algorithm: str, size: int) -> "hashlib._Hash":
    if algorithm == GIT_SHA1:
        hasher = hashlib.sha1()
        hasher.update(b"blob %d\0" % size)
        return hasher
    return hashlib.new(algorithm)


def hash_file(
    path: Path,
    algorithm: str,
    *,
    chunk_bytes: int = _DIGEST_CHUNK_BYTES,
    on_bytes: Callable[[int], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[int, str]:
    """Stream ``path`` once and return ``(byte_count, hexdigest)``.

    ``gitsha1`` reproduces a Git blob OID (SHA-1 over ``blob <size>\0`` plus
    content); the header uses the size at open time, so a file that changes
    while being read yields a mismatch. ``on_bytes`` receives each chunk
    length. ``should_stop`` is polled before every chunk and raises
    :class:`DigestCancelledError` when it returns True. I/O errors propagate.
    """
    path = Path(path)
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        hasher = _new_hasher(algorithm, size)
        total = 0
        while True:
            if should_stop is not None and should_stop():
                raise DigestCancelledError(f"hashing stopped for {path}")
            chunk = handle.read(chunk_bytes)
            if not chunk:
                break
            total += len(chunk)
            hasher.update(chunk)
            if on_bytes is not None:
                on_bytes(len(chunk))
    return total, hasher.hexdigest().lower()


def _stream_size_and_hexdigest(path: Path, algorithm: str) -> tuple[int, str] | None:
    """Stream ``path`` once; return ``(byte_count, hexdigest)`` or None.

    Size and digest must come from the same open handle so a mid-verify
    replacement cannot satisfy each check with a different file version.

    Variable-length (XOF) algorithms such as SHAKE require an explicit
    ``hexdigest(length)`` and are rejected unless explicitly supported.
    """
    if algorithm == GIT_SHA1:
        try:
            return hash_file(path, GIT_SHA1)
        except OSError:
            return None
    try:
        hasher = hashlib.new(algorithm)
    except ValueError:
        return None
    # digest_size == 0 marks SHAKE / other XOFs; no-arg hexdigest would raise.
    if hasher.digest_size == 0:
        return None
    # Match size-check behavior: I/O failures reject the file, not raise.
    try:
        total = 0
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(_DIGEST_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                hasher.update(chunk)
    except OSError:
        return None
    return total, hasher.hexdigest().lower()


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

        # None means "no digest available"; "" and other strings must be checked
        # when hash_verify is on (empty/malformed strings fail via _parse_digest).
        if not self.hash_verify or digest is None:
            try:
                actual_size = path.stat().st_size
            except OSError:
                return False
            return actual_size == expected_size

        parsed = _parse_digest(digest)
        if parsed is None:
            return False

        algorithm, expected_hex = parsed
        streamed = _stream_size_and_hexdigest(path, algorithm)
        if streamed is None:
            return False
        actual_size, actual_hex = streamed
        return actual_size == expected_size and actual_hex == expected_hex
