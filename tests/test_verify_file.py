"""Verification and verify_file against real temporary files."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hf_pull.application.verify_file import verify_file
from hf_pull.domain.verification import Verification


def _sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def test_rejects_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "gone.bin"
    assert Verification().verify(missing, expected_size=0) is False
    assert verify_file(path=missing, expected_size=0) is False


def test_rejects_byte_count_mismatch(tmp_path: Path) -> None:
    path = tmp_path / "partial.bin"
    path.write_bytes(b"abc")
    assert Verification().verify(path, expected_size=2) is False
    assert verify_file(path=path, expected_size=10) is False


def test_accepts_matching_zero_byte_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    assert path.stat().st_size == 0
    assert Verification().verify(path, expected_size=0) is True
    assert verify_file(path=path, expected_size=0) is True


def test_accepts_matching_size_without_digest(tmp_path: Path) -> None:
    data = b"hello-hf-pull"
    path = tmp_path / "ok.bin"
    path.write_bytes(data)
    assert Verification().verify(path, expected_size=len(data)) is True
    assert verify_file(path=path, expected_size=len(data)) is True


def test_skips_digest_when_hash_verify_disabled(tmp_path: Path) -> None:
    data = b"same-size-wrong-hash"
    path = tmp_path / "skip-hash.bin"
    path.write_bytes(data)
    wrong = "sha256:" + ("0" * 64)
    assert (
        Verification(hash_verify=False).verify(
            path, expected_size=len(data), digest=wrong
        )
        is True
    )
    assert (
        verify_file(
            path=path,
            expected_size=len(data),
            digest=wrong,
            hash_verify=False,
        )
        is True
    )


def test_skips_digest_when_not_provided_even_if_hash_verify(tmp_path: Path) -> None:
    data = b"size-only"
    path = tmp_path / "no-digest.bin"
    path.write_bytes(data)
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=len(data), digest=None
        )
        is True
    )
    assert (
        verify_file(
            path=path,
            expected_size=len(data),
            digest=None,
            hash_verify=True,
        )
        is True
    )


def test_rejects_empty_string_digest_when_hash_verify_enabled(
    tmp_path: Path,
) -> None:
    """digest=None skips hash check; digest='' is present but invalid → fail.

    With hash_verify off, both values are ignored and size match still passes.
    """
    data = b"empty-digest-guard"
    path = tmp_path / "empty-str-digest.bin"
    path.write_bytes(data)
    size = len(data)

    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=size, digest=None
        )
        is True
    )
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=size, digest=""
        )
        is False
    )
    assert (
        verify_file(
            path=path,
            expected_size=size,
            digest="",
            hash_verify=True,
        )
        is False
    )

    assert (
        Verification(hash_verify=False).verify(
            path, expected_size=size, digest=""
        )
        is True
    )
    assert (
        verify_file(
            path=path,
            expected_size=size,
            digest="",
            hash_verify=False,
        )
        is True
    )


def test_accepts_matching_digest_when_enabled(tmp_path: Path) -> None:
    data = b"digest-ok-payload"
    path = tmp_path / "digest-ok.bin"
    path.write_bytes(data)
    digest = _sha256_digest(data)
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=len(data), digest=digest
        )
        is True
    )
    assert (
        verify_file(
            path=path,
            expected_size=len(data),
            digest=digest,
            hash_verify=True,
        )
        is True
    )


def test_rejects_wrong_digest_same_size_when_hash_verify_enabled(
    tmp_path: Path,
) -> None:
    data = b"same-bytes"
    path = tmp_path / "wrong-digest.bin"
    path.write_bytes(data)
    wrong = "sha256:" + ("ab" * 32)
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=len(data), digest=wrong
        )
        is False
    )
    assert (
        verify_file(
            path=path,
            expected_size=len(data),
            digest=wrong,
            hash_verify=True,
        )
        is False
    )


def test_rejects_unsupported_digest_format_when_hash_verify_enabled(
    tmp_path: Path,
) -> None:
    data = b"x"
    path = tmp_path / "bad-format.bin"
    path.write_bytes(data)
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=1, digest="not-a-digest"
        )
        is False
    )


def test_rejects_unsupported_algorithm_when_hash_verify_enabled(
    tmp_path: Path,
) -> None:
    data = b"y"
    path = tmp_path / "bad-algo.bin"
    path.write_bytes(data)
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=1, digest="notahash:deadbeef"
        )
        is False
    )


def test_rejects_shake_digest_without_raising(tmp_path: Path) -> None:
    """SHAKE is accepted by hashlib.new but needs hexdigest(length).

    With hash verify on and a size-matching file, an unsupported SHAKE
    digest must return False — not raise TypeError.
    """
    data = b"shake-payload"
    path = tmp_path / "shake.bin"
    path.write_bytes(data)
    # Plausible Hub-style digest; verifier does not support variable-length XOFs.
    digest = "shake_128:" + ("ab" * 16)
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=len(data), digest=digest
        )
        is False
    )
    assert (
        verify_file(
            path=path,
            expected_size=len(data),
            digest=digest,
            hash_verify=True,
        )
        is False
    )


def test_rejects_digest_io_error_without_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Size can match, then digest open/read fails — return False, do not raise.

    Mimics the file disappearing (or becoming unreadable) after the size
    check succeeds: open raises OSError during the digest stream.
    """
    data = b"digest-io-fail"
    path = tmp_path / "io-fail.bin"
    path.write_bytes(data)
    digest = _sha256_digest(data)
    target = path.resolve()
    real_open = Path.open

    def open_raising_oserror(
        self: Path, *args: object, **kwargs: object
    ) -> object:
        if self.resolve() == target:
            raise OSError("simulated digest read failure")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_raising_oserror)

    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=len(data), digest=digest
        )
        is False
    )
    assert (
        verify_file(
            path=path,
            expected_size=len(data),
            digest=digest,
            hash_verify=True,
        )
        is False
    )


def test_rejects_when_file_swapped_between_size_and_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Size and digest must come from one stream — mid-verify swap fails.

    A correctly sized original can pass a separate size check, then a
    differently sized replacement with the expected digest can pass a
    later hash read. Require both checks from the same open so that
    swap is rejected (neither version meets both requirements).
    """
    original = b"correct-size-wrong-hash!!"  # length used as expected_size
    replacement = b"digest-match-but-different-len"
    assert len(original) != len(replacement)

    path = tmp_path / "swap.bin"
    path.write_bytes(original)
    digest = _sha256_digest(replacement)
    expected_size = len(original)
    target = path.resolve()
    real_open = Path.open

    def open_after_swap(self: Path, *args: object, **kwargs: object) -> object:
        mode = args[0] if args else kwargs.get("mode", "r")
        # Only swap on the digest read open — not on our own rewrite.
        if self.resolve() == target and mode == "rb":
            # Replace after any prior size/stat check would have seen original.
            with real_open(path, "wb") as out:
                out.write(replacement)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_after_swap)

    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=expected_size, digest=digest
        )
        is False
    )
    # Reset to original so verify_file sees the same swap-on-open race.
    with real_open(path, "wb") as out:
        out.write(original)
    assert (
        verify_file(
            path=path,
            expected_size=expected_size,
            digest=digest,
            hash_verify=True,
        )
        is False
    )


def test_zero_byte_file_with_matching_empty_digest(tmp_path: Path) -> None:
    path = tmp_path / "empty-digest.bin"
    path.write_bytes(b"")
    digest = _sha256_digest(b"")
    assert (
        Verification(hash_verify=True).verify(
            path, expected_size=0, digest=digest
        )
        is True
    )
    assert (
        verify_file(
            path=path,
            expected_size=0,
            digest=digest,
            hash_verify=True,
        )
        is True
    )
