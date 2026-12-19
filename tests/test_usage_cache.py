"""Status polls must not walk the model folder again while Verify runs."""

from __future__ import annotations

from pathlib import Path

from hf_pull.application.list_models import list_models, model_usage
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.infrastructure.download_store import DownloadStore


class CountingStore(DownloadStore):
    def __init__(self, dest_dir: Path) -> None:
        super().__init__(dest_dir)
        self.walks = 0

    def local_usage(self, repo_id: str) -> tuple[int, int]:
        self.walks += 1
        return super().local_usage(repo_id)


def _store(tmp_path: Path) -> CountingStore:
    store = CountingStore(tmp_path)
    store.ensure_model("org/m")
    (store.model_dir("org/m") / "a.bin").write_bytes(b"x" * 10)
    return store


def test_list_walks_once_per_row_even_with_estimate(tmp_path: Path) -> None:
    store = _store(tmp_path)
    rows = list_models(store=store, claims=TransferClaims(), with_verify_estimate=True)
    assert store.walks == 1
    assert rows[0]["size_bytes"] == 10
    assert rows[0]["file_count"] == 1


def test_verify_reuses_last_size_instead_of_walking(tmp_path: Path) -> None:
    store = _store(tmp_path)
    claims = TransferClaims()
    list_models(store=store, claims=claims)
    assert store.walks == 1

    claims.try_claim_verify("org/m")
    for _ in range(5):
        rows = list_models(store=store, claims=claims)
        assert rows[0]["activity"] == "verify"
        assert rows[0]["size_bytes"] == 10
    assert store.walks == 1

    claims.release("org/m")
    (store.model_dir("org/m") / "b.bin").write_bytes(b"y" * 5)
    rows = list_models(store=store, claims=claims)
    assert store.walks == 2
    assert rows[0]["size_bytes"] == 15


def test_verify_without_earlier_size_walks_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert model_usage(store, "org/m", activity="verify") == (10, 1)
    assert model_usage(store, "org/m", activity="verify") == (10, 1)
    assert store.walks == 1
