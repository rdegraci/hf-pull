"""Open panel during Verify: no full reconcile, no repeat Hub/disk work."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hf_pull.application.get_model_detail import get_model_detail
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.download_store import DownloadStore

REPO = "org/m"


def _setup(tmp_path: Path) -> tuple[DownloadStore, dict[str, int]]:
    store = DownloadStore(tmp_path)
    store.ensure_model(REPO)
    root = store.model_dir(REPO)
    (root / "full.bin").write_bytes(b"x" * 10)
    (root / "short.bin").write_bytes(b"x" * 3)
    return store, {"inventory": 0, "reconcile": 0}


def _hooks(calls: dict[str, int]) -> dict[str, Any]:
    files = [
        RepoFile(path="full.bin", expected_size=10),
        RepoFile(path="short.bin", expected_size=10),
        RepoFile(path="gone.bin", expected_size=10),
    ]

    def inventory(_repo: str, **_k: Any) -> list[RepoFile]:
        calls["inventory"] += 1
        return files

    def reconcile(*_a: Any, **_k: Any) -> list[Any]:
        calls["reconcile"] += 1
        raise AssertionError("full reconcile must not run during Verify")

    return {"inventory": inventory, "reconcile": reconcile}


def test_verify_detail_uses_sizes_and_skips_reconcile(tmp_path: Path) -> None:
    store, calls = _setup(tmp_path)
    claims = TransferClaims()
    claims.try_claim_verify(REPO)
    detail = get_model_detail(REPO, store=store, claims=claims, **_hooks(calls))
    status = {row["path"]: row["status"] for row in detail["files"]}
    assert status == {
        "full.bin": "complete",
        "short.bin": "incomplete",
        "gone.bin": "missing",
    }
    assert detail["activity"] == "verify"
    assert calls == {"inventory": 1, "reconcile": 0}


def test_verify_detail_polls_reuse_rows(tmp_path: Path) -> None:
    store, calls = _setup(tmp_path)
    claims = TransferClaims()
    claims.try_claim_verify(REPO)
    hooks = _hooks(calls)
    for _ in range(5):
        get_model_detail(REPO, store=store, claims=claims, **hooks)
    assert calls["inventory"] == 1


def test_full_reconcile_returns_after_verify(tmp_path: Path) -> None:
    store, calls = _setup(tmp_path)
    claims = TransferClaims()
    claims.try_claim_verify(REPO)
    get_model_detail(REPO, store=store, claims=claims, **_hooks(calls))
    claims.release(REPO)
    detail = get_model_detail(
        REPO,
        store=store,
        claims=claims,
        inventory=lambda *_a, **_k: [],
        reconcile=lambda *_a, **_k: [],
    )
    assert detail["activity"] == "idle"
    claims.try_claim_verify(REPO)
    get_model_detail(REPO, store=store, claims=claims, **_hooks(calls))
    assert calls["inventory"] == 2
