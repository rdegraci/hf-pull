"""reconcile_model: mixed local states, verification, and resume skips."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hf_pull.application.reconcile_model import reconcile_model
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile


class FakeDownloadStore:
    """Minimal DownloadStore stand-in for reconcile classification tests."""

    def __init__(
        self,
        root: Path,
        inspections: dict[str, dict[str, Any]],
    ) -> None:
        self._root = root
        self._inspections = inspections

    def model_dir(self, repo_id: str) -> Path:
        return self._root / repo_id.replace("/", "__")

    def inspect_file(self, repo_id: str, relative_path: str) -> dict[str, Any]:
        del repo_id
        return dict(self._inspections[relative_path])


def test_file_status_classify_distinguishes_partial_from_absent():
    assert (
        FileStatus.classify(
            present=False, incomplete_artifact=False, verified=False
        )
        is FileStatus.MISSING
    )
    assert (
        FileStatus.classify(
            present=False, incomplete_artifact=True, verified=False
        )
        is FileStatus.INCOMPLETE
    )
    assert (
        FileStatus.classify(
            present=True, incomplete_artifact=False, verified=True
        )
        is FileStatus.COMPLETE
    )
    assert (
        FileStatus.classify(
            present=True, incomplete_artifact=False, verified=False
        )
        is FileStatus.INCOMPLETE
    )


def test_reconcile_mixed_states_and_skips_verified(tmp_path: Path):
    inventory = [
        RepoFile(path="complete.bin", expected_size=100, digest="abc"),
        RepoFile(path="partial.bin", expected_size=200, digest=None),
        RepoFile(path="missing.bin", expected_size=50, digest=None),
        RepoFile(path="staged.bin", expected_size=75, digest=None),
    ]
    store = FakeDownloadStore(
        tmp_path,
        {
            "complete.bin": {
                "present": True,
                "size": 100,
                "incomplete": False,
            },
            "partial.bin": {
                "present": True,
                "size": 40,
                "incomplete": False,
            },
            "missing.bin": {
                "present": False,
                "size": 0,
                "incomplete": False,
            },
            "staged.bin": {
                "present": False,
                "size": 0,
                "incomplete": True,
            },
        },
    )

    def verify(
        *,
        path: Path,
        expected_size: int,
        digest: str | None = None,
        **kwargs: Any,
    ) -> bool:
        del digest, kwargs
        return path.name == "complete.bin" and expected_size == 100

    items = reconcile_model(
        "org/model",
        inventory,
        store=store,
        verify=verify,
    )

    by_path = {item.file.path: item for item in items}
    assert by_path["complete.bin"].status is FileStatus.COMPLETE
    assert by_path["complete.bin"].local_size == 100
    assert by_path["partial.bin"].status is FileStatus.INCOMPLETE
    assert by_path["partial.bin"].local_size == 40
    assert by_path["missing.bin"].status is FileStatus.MISSING
    assert by_path["staged.bin"].status is FileStatus.INCOMPLETE
    assert not by_path["complete.bin"].needs_download
    assert by_path["partial.bin"].needs_download
    assert by_path["missing.bin"].needs_download
    assert by_path["staged.bin"].needs_download


def test_reconcile_failed_digest_is_incomplete(tmp_path: Path):
    inventory = [
        RepoFile(path="bad-digest.bin", expected_size=10, digest="deadbeef"),
    ]
    store = FakeDownloadStore(
        tmp_path,
        {
            "bad-digest.bin": {
                "present": True,
                "size": 10,
                "incomplete": False,
            },
        },
    )

    def verify_fail(*, path: Path, expected_size: int, digest: str | None = None, **kwargs: Any) -> bool:
        del path, expected_size, digest, kwargs
        return False

    items = reconcile_model(
        "org/model",
        inventory,
        store=store,
        verify=verify_fail,
        hash_verify=True,
    )

    assert len(items) == 1
    assert items[0].status is FileStatus.INCOMPLETE
    assert items[0].local_size == 10


def test_reconcile_accepts_mapping_inventory(tmp_path: Path):
    store = FakeDownloadStore(
        tmp_path,
        {"a.bin": {"present": False, "size": 0, "incomplete": False}},
    )
    items = reconcile_model(
        "org/model",
        [{"path": "a.bin", "expected_size": 3, "digest": None}],
        store=store,
        verify=lambda **kwargs: False,
    )
    assert items[0].file.path == "a.bin"
    assert items[0].status is FileStatus.MISSING


def test_reconcile_requires_store():
    with pytest.raises(TypeError):
        reconcile_model("org/model", [])
