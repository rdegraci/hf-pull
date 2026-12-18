"""build_work_queue: largest-first by expected size with deterministic ties."""

from __future__ import annotations

from hf_pull.application.build_work_queue import build_work_queue
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.domain.work_item import WorkItem


def _item(
    path: str,
    expected_size: int,
    status: FileStatus,
    *,
    local_size: int = 0,
) -> WorkItem:
    return WorkItem(
        file=RepoFile(path=path, expected_size=expected_size),
        status=status,
        local_size=local_size,
    )


def test_build_work_queue_excludes_complete_and_orders_largest_first():
    reconciled = [
        _item("small-missing.bin", 10, FileStatus.MISSING),
        _item("complete.bin", 9999, FileStatus.COMPLETE, local_size=9999),
        _item("large-partial.bin", 1000, FileStatus.INCOMPLETE, local_size=50),
        _item("medium-missing.bin", 100, FileStatus.MISSING),
    ]

    queue = build_work_queue(reconciled)

    assert [item.file.path for item in queue] == [
        "large-partial.bin",
        "medium-missing.bin",
        "small-missing.bin",
    ]
    assert all(item.status is not FileStatus.COMPLETE for item in queue)


def test_build_work_queue_orders_by_expected_not_local_bytes():
    """A large missing file outranks a smaller file with more bytes on disk."""
    reconciled = [
        _item("tiny-on-disk.bin", 20, FileStatus.INCOMPLETE, local_size=19),
        _item("huge-missing.bin", 5000, FileStatus.MISSING, local_size=0),
        _item("mid-partial.bin", 100, FileStatus.INCOMPLETE, local_size=90),
    ]

    queue = build_work_queue(reconciled)

    assert [item.file.path for item in queue] == [
        "huge-missing.bin",
        "mid-partial.bin",
        "tiny-on-disk.bin",
    ]
    assert queue[0].local_size == 0
    assert queue[0].file.expected_size == 5000


def test_build_work_queue_tie_break_is_path_ascending():
    reconciled = [
        _item("z.bin", 100, FileStatus.MISSING),
        _item("a.bin", 100, FileStatus.INCOMPLETE, local_size=1),
        _item("m.bin", 100, FileStatus.MISSING),
    ]

    queue = build_work_queue(reconciled)

    assert [item.file.path for item in queue] == ["a.bin", "m.bin", "z.bin"]


def test_work_item_queue_sort_key_uses_expected_size():
    large_missing = _item("b.bin", 200, FileStatus.MISSING, local_size=0)
    small_partial = _item("a.bin", 50, FileStatus.INCOMPLETE, local_size=49)

    assert large_missing.queue_sort_key() < small_partial.queue_sort_key()
