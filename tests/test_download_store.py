"""DownloadStore: durable records, guarded inspection, neighbor-safe removal."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from hf_pull.domain.model_repo import FileOutcome, ModelRepo
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.download_store import DownloadStore, PathEscapeError


def test_fresh_store_reopens_records_inventory_and_outcomes(tmp_path: Path) -> None:
    dest = tmp_path / "downloads"
    store = DownloadStore(dest)
    repo = store.ensure_model("org/weights")

    inventory = (
        RepoFile(path="large.bin", expected_size=100, digest="sha256:abc"),
        RepoFile(path="small.bin", expected_size=10, digest=None),
    )
    store.update_inventory("org/weights", inventory)
    store.update_file_outcome(
        "org/weights",
        FileOutcome(
            path="large.bin",
            outcome="complete",
            status="complete",
            expected_size=100,
            progress_bytes=100,
            transfer_path="http",
            retry_count=0,
        ),
    )
    store.update_file_outcome(
        "org/weights",
        FileOutcome(
            path="small.bin",
            outcome="failed",
            status="incomplete",
            expected_size=10,
            progress_bytes=4,
            transfer_path="http",
            retry_count=2,
            error="hang",
        ),
    )

    model_dir = store.model_dir("org/weights")
    (model_dir / "large.bin").write_bytes(b"x" * 100)
    (model_dir / "small.bin.part").write_bytes(b"abcd")

    fresh = DownloadStore(dest)
    assert fresh.has_model("org/weights")
    reopened = fresh.get_model("org/weights")

    assert isinstance(reopened, ModelRepo)
    assert reopened.repo_id == "org/weights"
    assert reopened.local_dir == model_dir
    assert [item.path for item in reopened.inventory] == ["large.bin", "small.bin"]
    assert reopened.inventory[0].expected_size == 100
    assert reopened.inventory[0].digest == "sha256:abc"

    large = reopened.outcome_for("large.bin")
    small = reopened.outcome_for("small.bin")
    assert large is not None
    assert large.outcome == "complete"
    assert large.transfer_path == "http"
    assert small is not None
    assert small.outcome == "failed"
    assert small.progress_bytes == 4
    assert small.retry_count == 2
    assert small.error == "hang"

    assert fresh.model_dir("org/weights") == model_dir
    assert (model_dir / "large.bin").is_file()
    assert (model_dir / "small.bin.part").is_file()


def test_atomic_record_update_survives_reopen(tmp_path: Path) -> None:
    dest = tmp_path / "downloads"
    store = DownloadStore(dest)
    store.ensure_model("org/m")
    store.save_model_record(
        ModelRepo(
            repo_id="org/m",
            local_dir=store.model_dir("org/m"),
            inventory=(RepoFile(path="a.bin", expected_size=5),),
            file_outcomes={
                "a.bin": FileOutcome(
                    path="a.bin",
                    outcome="complete",
                    expected_size=5,
                    progress_bytes=5,
                )
            },
        )
    )

    fresh = DownloadStore(dest)
    record = fresh.get_model("org/m")
    assert len(record.inventory) == 1
    assert record.file_outcomes["a.bin"].outcome == "complete"


def test_partial_byte_accounting_includes_staged_not_neighbors(
    tmp_path: Path,
) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/a")
    store.ensure_model("org/b")

    a_dir = store.model_dir("org/a")
    b_dir = store.model_dir("org/b")
    (a_dir / "done.bin").write_bytes(b"0123456789")  # 10 final
    (a_dir / "gap.bin.part").write_bytes(b"xyz")  # 3 staged
    (b_dir / "other.bin").write_bytes(b"neighbor-bytes")  # neighbor only

    assert store.local_size("org/a") == 13
    assert store.local_size("org/b") == len(b"neighbor-bytes")

    info = store.inspect_file("org/a", "gap.bin")
    assert info["present"] is False
    assert info["incomplete"] is True
    assert info["incomplete_artifact"] is True
    assert info["staged"] is True
    assert info["size"] == 3

    done = store.inspect_file("org/a", "done.bin")
    assert done["present"] is True
    assert done["incomplete"] is False
    assert done["size"] == 10
    assert done["staged"] is False


def test_staging_distinct_from_final(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/model")
    model_dir = store.model_dir("org/model")
    (model_dir / "shard.bin").write_bytes(b"final-data")
    (model_dir / "shard.bin.part").write_bytes(b"stale-partial")

    info = store.inspect_file("org/model", "shard.bin")
    assert info["present"] is True
    assert info["incomplete"] is False
    assert info["size"] == len(b"final-data")
    # Staged sibling may still exist on disk but final wins for classification.
    assert Path(info["staged_path"]).name == "shard.bin.part"
    assert Path(info["final_path"]).name == "shard.bin"


def test_inspect_rejects_traversal(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/model")
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")

    with pytest.raises(PathEscapeError):
        store.inspect_file("org/model", "../secret.txt")
    with pytest.raises(PathEscapeError):
        store.inspect_file("org/model", "..")
    with pytest.raises(PathEscapeError):
        store.inspect_file("org/model", "/etc/passwd")


def test_inspect_rejects_symlink_escape(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/model")
    model_dir = store.model_dir("org/model")
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"escaped")
    link = model_dir / "leak.bin"
    link.symlink_to(outside)

    with pytest.raises(PathEscapeError):
        store.inspect_file("org/model", "leak.bin")


def test_local_size_ignores_symlink_escape(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/model")
    model_dir = store.model_dir("org/model")
    (model_dir / "ok.bin").write_bytes(b"abc")
    outside = tmp_path / "huge.bin"
    outside.write_bytes(b"x" * 1000)
    (model_dir / "leak.bin").symlink_to(outside)

    assert store.local_size("org/model") == 3


def test_remove_leaves_neighboring_models(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/keep")
    store.ensure_model("org/drop")
    keep_dir = store.model_dir("org/keep")
    drop_dir = store.model_dir("org/drop")
    (keep_dir / "a.bin").write_bytes(b"keep")
    (drop_dir / "b.bin").write_bytes(b"drop")

    store.update_inventory(
        "org/keep",
        [RepoFile(path="a.bin", expected_size=4)],
    )
    store.update_inventory(
        "org/drop",
        [RepoFile(path="b.bin", expected_size=4)],
    )

    store.remove_model("org/drop")

    assert store.has_model("org/keep")
    assert not store.has_model("org/drop")
    assert keep_dir.is_dir()
    assert (keep_dir / "a.bin").read_bytes() == b"keep"
    assert not drop_dir.exists()

    fresh = DownloadStore(tmp_path / "downloads")
    assert fresh.has_model("org/keep")
    assert not fresh.has_model("org/drop")
    assert fresh.get_model("org/keep").inventory[0].path == "a.bin"


def test_remove_refuses_symlink_model_folder(tmp_path: Path) -> None:
    dest = tmp_path / "downloads"
    store = DownloadStore(dest)
    store.ensure_model("org/link")
    # Replace the real folder with a symlink to an outside tree.
    model_dir = store.model_dir("org/link")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "victim.bin").write_bytes(b"do-not-delete")
    shutil.rmtree(model_dir)
    model_dir.symlink_to(elsewhere)

    with pytest.raises(PathEscapeError):
        store.remove_model("org/link")
    assert (elsewhere / "victim.bin").is_file()


def test_ensure_model_idempotent_preserves_record(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/m")
    store.update_inventory(
        "org/m",
        [RepoFile(path="x.bin", expected_size=1)],
    )
    again = store.ensure_model("org/m")
    assert again.inventory[0].path == "x.bin"
    assert store.list_repo_ids().count("org/m") == 1
