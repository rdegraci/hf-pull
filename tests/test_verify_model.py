"""Verify button and Cancel: hashing, saved results, claims, routes."""

from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hf_pull.application import verify_model as verify_mod
from hf_pull.application.reconcile_model import reconcile_model
from hf_pull.application.run_model_download import (
    reset_download_states,
    run_model_download,
)
from hf_pull.application.transfer_claims import (
    ClaimKind,
    ModelBusyError,
    NothingToCancelError,
    OperationCancelledError,
    TransferClaims,
)
from hf_pull.application.transfer_one_file import transfer_one_file
from hf_pull.application.update_model import update_model
from hf_pull.application.verify_model import (
    reset_verify_states,
    verify_model,
    verify_status,
)
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.domain.verification import (
    DigestCancelledError,
    hash_file,
    parse_supported_digest,
)
from hf_pull.domain.work_item import WorkItem
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.infrastructure.hub_client import _entry_digest
from hf_pull.infrastructure.volume_info import is_network_path, parse_mount_table
from hf_pull.server import create_app

REPO = "org/check"
BIG = b"large-file-content " * 5000
SMALL = b'{"model_type": "tiny"}\n'


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


@pytest.fixture(autouse=True)
def _clean_states() -> Any:
    reset_download_states()
    reset_verify_states()
    yield
    reset_download_states()
    reset_verify_states()


@pytest.fixture
def store(tmp_path: Path) -> DownloadStore:
    s = DownloadStore(tmp_path / "downloads")
    s.ensure_model(REPO)
    d = s.model_dir(REPO)
    (d / "model.safetensors").write_bytes(BIG)
    (d / "config.json").write_bytes(SMALL)
    return s


@pytest.fixture
def claims() -> TransferClaims:
    return TransferClaims()


def _inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
    del repo_id, kwargs
    return [
        RepoFile(
            path="model.safetensors",
            expected_size=len(BIG),
            digest=f"sha256:{_sha256(BIG)}",
            revision="a" * 40,
        ),
        RepoFile(
            path="config.json",
            expected_size=len(SMALL),
            digest=f"gitsha1:{_git_sha1(SMALL)}",
            revision="a" * 40,
        ),
    ]


def _run_verify(store: DownloadStore, claims: TransferClaims, **kw: Any) -> dict:
    return verify_model(
        REPO,
        store=store,
        claims=claims,
        inventory=kw.pop("inventory", _inventory),
        background=False,
        detect_network=lambda _p: True,
        **kw,
    )


# ---- claims -----------------------------------------------------------------


def test_verify_claim_blocks_download_delete_and_second_verify() -> None:
    claims = TransferClaims()
    claims.try_claim_verify(REPO)
    with pytest.raises(ModelBusyError, match="verify in progress"):
        claims.try_claim_download(REPO)
    with pytest.raises(ModelBusyError, match="verify in progress"):
        claims.try_claim_delete(REPO)
    with pytest.raises(ModelBusyError, match="verify already in progress"):
        claims.try_claim_verify(REPO)
    claims.release(REPO)
    claims.try_claim_download(REPO)
    with pytest.raises(ModelBusyError):
        claims.try_claim_verify(REPO)


def test_request_cancel_sets_event_and_release_drops_it() -> None:
    claims = TransferClaims()
    with pytest.raises(NothingToCancelError):
        claims.request_cancel(REPO)
    claims.try_claim_download(REPO)
    event = claims.cancel_event(REPO)
    assert event is not None and not event.is_set()
    assert claims.request_cancel(REPO) is ClaimKind.DOWNLOAD
    assert event.is_set() and claims.is_cancel_requested(REPO)
    claims.release(REPO)
    assert claims.cancel_event(REPO) is None
    claims.try_claim_delete(REPO)
    with pytest.raises(NothingToCancelError):
        claims.request_cancel(REPO)


# ---- hashing and Hub digests ------------------------------------------------


def test_hash_file_matches_sha256_and_git_blob(tmp_path: Path) -> None:
    path = tmp_path / "f.bin"
    path.write_bytes(BIG)
    seen: list[int] = []
    size, digest = hash_file(path, "sha256", chunk_bytes=1000, on_bytes=seen.append)
    assert (size, digest) == (len(BIG), _sha256(BIG))
    assert sum(seen) == len(BIG) and max(seen) == 1000
    assert hash_file(path, "gitsha1")[1] == _git_sha1(BIG)


def test_hash_file_stops_when_asked(tmp_path: Path) -> None:
    path = tmp_path / "f.bin"
    path.write_bytes(BIG)
    reads: list[int] = []
    with pytest.raises(DigestCancelledError):
        hash_file(
            path,
            "sha256",
            chunk_bytes=100,
            on_bytes=reads.append,
            should_stop=lambda: len(reads) >= 3,
        )
    assert len(reads) == 3


def test_parse_supported_digest_checks_length() -> None:
    assert parse_supported_digest("sha256:" + "a" * 64) == ("sha256", "a" * 64)
    assert parse_supported_digest("gitsha1:" + "b" * 40) == ("gitsha1", "b" * 40)
    assert parse_supported_digest("gitsha1:" + "b" * 64) is None
    assert parse_supported_digest("md5:" + "c" * 32) is None
    assert parse_supported_digest(None) is None


def test_hub_entry_digest_uses_git_blob_for_small_files() -> None:
    lfs_entry = {"path": "w", "size": 1, "lfs": {"sha256": "A" * 64}, "blob_id": "1" * 40}
    small_entry = {"path": "c", "size": 1, "blob_id": "F" * 40}
    assert _entry_digest(lfs_entry) == "sha256:" + "a" * 64
    assert _entry_digest(small_entry) == "gitsha1:" + "f" * 40
    assert _entry_digest({"path": "x", "size": 1}) is None


# ---- verify_model -----------------------------------------------------------


def test_verify_writes_sums_and_marks_files_verified(
    store: DownloadStore, claims: TransferClaims
) -> None:
    result = _run_verify(store, claims)
    model_dir = store.model_dir(REPO)
    sums = (model_dir / ".hf_pull_sha256sums.txt").read_text(encoding="utf-8")
    assert sums == f"{_sha256(BIG)}  model.safetensors\n"
    record = store.load_verify_record(REPO)
    assert record["state"] == "done"
    assert {k: v["result"] for k, v in record["files"].items()} == {
        "model.safetensors": "verified",
        "config.json": "verified",
    }
    assert result["to_hash"] == 2
    assert verify_status(REPO, store=store)["label"] == "verified"
    assert not claims.is_busy(REPO)
    # Metadata files never count toward the model size.
    assert store.local_size(REPO) == len(BIG) + len(SMALL)


def test_verify_skips_unchanged_files_and_rechecks_changed(
    store: DownloadStore, claims: TransferClaims
) -> None:
    _run_verify(store, claims)
    again = _run_verify(store, claims)
    assert again["to_hash"] == 0 and again["skipped"] == 2

    config = store.model_dir(REPO) / "config.json"
    stat = config.stat()
    os.utime(config, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    third = _run_verify(store, claims)
    assert third["to_hash"] == 1 and third["skipped"] == 1


def test_verify_reports_failed_and_missing(
    store: DownloadStore, claims: TransferClaims
) -> None:
    model_dir = store.model_dir(REPO)
    (model_dir / "model.safetensors").write_bytes(b"X" * len(BIG))
    (model_dir / "config.json").unlink()
    _run_verify(store, claims)
    record = store.load_verify_record(REPO)
    files = record["files"]
    assert files["model.safetensors"]["result"] == "failed"
    assert "expected" in files["model.safetensors"]["detail"]
    assert files["config.json"]["result"] == "missing"
    status = verify_status(REPO, store=store)
    assert status["label"] == "1 failed"
    assert status["files"]["model.safetensors"] == "failed"
    # Failed files are kept on disk.
    assert (model_dir / "model.safetensors").is_file()


def test_verify_size_mismatch_fails_without_hashing(
    store: DownloadStore, claims: TransferClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    (store.model_dir(REPO) / "model.safetensors").write_bytes(b"short")
    hashed: list[str] = []
    real = verify_mod.hash_file

    def spy(path: Path, algorithm: str, **kw: Any) -> Any:
        hashed.append(Path(path).name)
        return real(path, algorithm, **kw)

    monkeypatch.setattr(verify_mod, "hash_file", spy)
    _run_verify(store, claims)
    files = store.load_verify_record(REPO)["files"]
    assert files["model.safetensors"]["result"] == "failed"
    assert "size 5" in files["model.safetensors"]["detail"]
    assert hashed == ["config.json"]


def test_cancel_stops_verify_keeps_finished_results_and_resumes(
    store: DownloadStore, claims: TransferClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = verify_mod.hash_file

    def cancel_on_big(path: Path, algorithm: str, **kw: Any) -> Any:
        if Path(path).name == "model.safetensors":
            claims.request_cancel(REPO)
        return real(path, algorithm, **kw)

    monkeypatch.setattr(verify_mod, "hash_file", cancel_on_big)
    _run_verify(store, claims, workers=1)
    record = store.load_verify_record(REPO)
    assert record["state"] == "cancelled"
    # config.json sorts first and finished before the cancel.
    assert record["files"]["config.json"]["result"] == "verified"
    assert record["files"]["model.safetensors"]["result"] == "unchecked"
    assert record["files"]["model.safetensors"]["detail"] == "cancelled"
    assert verify_status(REPO, store=store)["label"] == "verify cancelled"
    assert not claims.is_busy(REPO)

    monkeypatch.setattr(verify_mod, "hash_file", real)
    resumed = _run_verify(store, claims)
    assert resumed["skipped"] == 1 and resumed["to_hash"] == 1
    assert store.load_verify_record(REPO)["state"] == "done"


def test_cancel_does_not_advance_percent_or_save_per_skipped_file(
    store: DownloadStore, claims: TransferClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_dir = store.model_dir(REPO)
    extra = [f"shard-{i}.bin" for i in range(5)]
    for name in extra:
        (model_dir / name).write_bytes(BIG)

    def inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        return _inventory(repo_id, **kwargs) + [
            RepoFile(
                path=name,
                expected_size=len(BIG),
                digest=f"sha256:{_sha256(BIG)}",
                revision="a" * 40,
            )
            for name in extra
        ]

    real_hash = verify_mod.hash_file

    def cancel_on_big(path: Path, algorithm: str, **kw: Any) -> Any:
        if Path(path).name == "model.safetensors":
            claims.request_cancel(REPO)
        return real_hash(path, algorithm, **kw)

    real_save = store.save_verify_record
    saves: list[str] = []

    def spy_save(repo_id: str, record: dict) -> None:
        saves.append(verify_status(REPO, store=store)["label"])
        real_save(repo_id, record)

    monkeypatch.setattr(verify_mod, "hash_file", cancel_on_big)
    monkeypatch.setattr(store, "save_verify_record", spy_save)
    _run_verify(store, claims, inventory=inventory, workers=1)

    files = store.load_verify_record(REPO)["files"]
    assert all(files[name]["detail"] == "cancelled" for name in extra)
    # Start, config.json, the file cancelled mid-hash, and the final save.
    assert len(saves) == 4
    total = len(SMALL) + 6 * len(BIG)
    pct = len(SMALL) * 100_000 // total
    assert saves[-1] == (
        f"verifying {pct // 1_000}.{pct % 1_000:03d} % "
        f"({len(SMALL) / 1000:.3f} KB / {total / 1000:.3f} KB)"
    )


def test_format_percent_has_three_decimals_and_rounds_down() -> None:
    from hf_pull.application.verify_model import format_percent

    assert format_percent(0, 100) == "0.000"
    assert format_percent(1, 3) == "33.333"
    assert format_percent(2, 3) == "66.666"
    assert format_percent(1, 510_311_062_017) == "0.000"
    assert format_percent(50_000_000, 510_311_062_017) == "0.009"
    assert format_percent(99, 100) == "99.000"
    assert format_percent(99_999, 100_000) == "99.999"
    assert format_percent(100, 100) == "100.000"
    assert format_percent(150, 100) == "100.000"
    assert format_percent(0, 0) == "100.000"


def test_progress_label_shows_percent_and_matching_units() -> None:
    from hf_pull.application.verify_model import progress_label

    total = 510_311_062_017
    assert progress_label(6_298_000_000, total) == (
        "verifying 1.234 % (6.298 GB / 510.311 GB)"
    )
    assert progress_label(0, 5_000_000) == "verifying 0.000 % (0.000 MB / 5.000 MB)"
    assert progress_label(500, 2_000) == "verifying 25.000 % (0.500 KB / 2.000 KB)"
    assert progress_label(9, 3) == "verifying 100.000 % (0.003 KB / 0.003 KB)"


def test_network_estimate_uses_slow_nas_rate() -> None:
    from hf_pull.application.list_models import verify_estimate_label

    # 510 GB at 15 MB/s is about 9 h 27 min, not the old 1 h 25 min.
    label = verify_estimate_label(510_311_062_017, network=True)
    assert label == "Up to about 9 h 27 min on a network drive"
    assert verify_estimate_label(510_311_062_017, network=False).endswith("local disk")


def test_verify_writes_periodic_progress_lines(
    store: DownloadStore,
    claims: TransferClaims,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from hf_pull.application import progress_format

    monkeypatch.setattr(progress_format, "PROGRESS_LOG_SECONDS", 0.0)
    from hf_pull.logging_setup import get_logger

    caplog.set_level("INFO", logger="hf_pull")
    get_logger().addHandler(caplog.handler)
    try:
        _run_verify(store, claims, chunk_bytes=1000)
    finally:
        get_logger().removeHandler(caplog.handler)
    lines = [
        r.getMessage() for r in caplog.records if "verify progress" in r.getMessage()
    ]
    assert any("file=model.safetensors" in line for line in lines)
    assert all("percent=" in line and "rate=" in line for line in lines)
    assert any("percent=100.000" in line for line in lines)


def test_interrupted_verify_is_reported_after_restart(
    store: DownloadStore,
) -> None:
    store.save_verify_record(REPO, {"state": "running", "files": {}})
    assert verify_status(REPO, store=store)["label"] == "verify interrupted"


def test_live_verify_reports_percent_and_holds_claim(
    store: DownloadStore, claims: TransferClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()
    entered = threading.Event()
    real = verify_mod.hash_file

    def slow(path: Path, algorithm: str, **kw: Any) -> Any:
        if Path(path).name == "model.safetensors":
            entered.set()
            gate.wait(5)
        return real(path, algorithm, **kw)

    monkeypatch.setattr(verify_mod, "hash_file", slow)
    verify_model(
        REPO,
        store=store,
        claims=claims,
        inventory=_inventory,
        background=True,
        workers=1,
        detect_network=lambda _p: True,
    )
    assert entered.wait(5)
    status = verify_status(REPO, store=store)
    assert status["running"] is True
    assert status["label"].startswith("verifying ")
    assert status["files"]["model.safetensors"] == (
        f"verifying 0.000 % (0.000 KB / {len(BIG) / 1000:.3f} KB)"
    )
    assert claims.claim_kind(REPO) is ClaimKind.VERIFY
    gate.set()
    deadline = time.monotonic() + 5
    while claims.is_busy(REPO) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not claims.is_busy(REPO)
    assert verify_status(REPO, store=store)["label"] == "verified"


def test_verify_workers_follow_network_detection(
    store: DownloadStore, claims: TransferClaims, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="hf_pull.application.verify_model")
    verify_model(
        REPO, store=store, claims=claims, inventory=_inventory,
        background=False, detect_network=lambda _p: False,
    )
    assert "workers=2" in caplog.text
    caplog.clear()
    store.save_verify_record(REPO, {})
    verify_model(
        REPO, store=store, claims=claims, inventory=_inventory,
        background=False, detect_network=lambda _p: True,
    )
    assert "workers=1" in caplog.text


def test_parse_mount_table_and_network_detection() -> None:
    table = (
        "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)\n"
        "//;AUTH=No%20User@NAS3._afpovertcp._tcp.local/Public on /Volumes/Public "
        "(afpfs, nodev, nosuid, mounted by me)\n"
        "server:/export on /mnt/nfs type nfs4 (rw,relatime)\n"
    )
    rows = parse_mount_table(table)
    assert ("/Volumes/Public", "afpfs") in rows
    assert ("/mnt/nfs", "nfs4") in rows
    assert is_network_path("/Volumes/Public/models/x", mount_table=table)
    assert is_network_path("/mnt/nfs/a", mount_table=table)
    assert not is_network_path("/Users/me/models", mount_table=table)


# ---- Update re-downloads failed files ---------------------------------------


def test_reconcile_treats_failed_unchanged_file_as_incomplete(
    store: DownloadStore, claims: TransferClaims
) -> None:
    model_dir = store.model_dir(REPO)
    (model_dir / "model.safetensors").write_bytes(b"X" * len(BIG))
    _run_verify(store, claims)
    items = {i.file.path: i.status for i in reconcile_model(REPO, _inventory(REPO), store=store)}
    assert items["model.safetensors"] is FileStatus.INCOMPLETE
    assert items["config.json"] is FileStatus.COMPLETE

    big = model_dir / "model.safetensors"
    big.write_bytes(BIG)
    stat = big.stat()
    os.utime(big, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    items = {i.file.path: i.status for i in reconcile_model(REPO, _inventory(REPO), store=store)}
    assert items["model.safetensors"] is FileStatus.COMPLETE


def test_runner_removes_rejected_final_file_before_transfer(
    store: DownloadStore,
) -> None:
    model_dir = store.model_dir(REPO)
    final = model_dir / "model.safetensors"
    final.write_bytes(b"X" * len(BIG))
    metadata = model_dir / ".cache" / "huggingface" / "download" / "model.safetensors.metadata"
    metadata.parent.mkdir(parents=True)
    metadata.write_text("stale", encoding="utf-8")
    seen_existing: list[bool] = []

    def transfer(*, destination: Path, expected_size: int, **kw: Any) -> None:
        seen_existing.append(final.exists())
        Path(destination).write_bytes(BIG)

    item = WorkItem(
        file=_inventory(REPO)[0], status=FileStatus.INCOMPLETE, local_size=len(BIG)
    )
    run_model_download(
        REPO,
        store=store,
        queue=[item],
        max_retries=0,
        select_path=lambda *_a, **_k: "http",
        transfer=transfer,
        sleep=lambda _s: None,
    )
    assert seen_existing == [False]
    assert not metadata.exists()
    assert final.read_bytes() == BIG


# ---- Cancel for downloads ---------------------------------------------------


class _FakeWorker:
    def __init__(self) -> None:
        self.terminated = False

    def poll(self) -> int | None:
        return -15 if self.terminated else None

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return -15


def test_transfer_one_file_cancel_terminates_worker(tmp_path: Path) -> None:
    worker = _FakeWorker()
    with pytest.raises(OperationCancelledError):
        transfer_one_file(
            repo_id=REPO,
            relative_path="a.bin",
            transfer_path="http",
            destination=tmp_path / "a.bin.part",
            worker=worker,
            should_cancel=lambda: True,
            sleep=lambda _s: None,
        )
    assert worker.terminated


def test_runner_does_not_retry_cancelled_transfer(store: DownloadStore) -> None:
    calls: list[str] = []

    def transfer(**kw: Any) -> None:
        calls.append(kw["relative_path"])
        assert "should_cancel" in kw
        raise OperationCancelledError("stop")

    item = WorkItem(file=_inventory(REPO)[0], status=FileStatus.MISSING)
    (store.model_dir(REPO) / "model.safetensors").unlink()
    with pytest.raises(OperationCancelledError):
        run_model_download(
            REPO,
            store=store,
            queue=[item],
            max_retries=5,
            select_path=lambda *_a, **_k: "http",
            transfer=transfer,
            sleep=lambda _s: None,
            should_cancel=lambda: False,
        )
    assert calls == ["model.safetensors"]
    outcome = store.get_model(REPO).file_outcomes["model.safetensors"]
    assert outcome.error == "cancelled"
    assert outcome.outcome is None


def test_runner_stops_before_next_file_when_cancelled(store: DownloadStore) -> None:
    done: list[str] = []
    flag = {"stop": False}

    def transfer(*, relative_path: str, destination: Path, expected_size: int, **kw: Any) -> None:
        done.append(relative_path)
        Path(destination).write_bytes(b"x" * expected_size)
        flag["stop"] = True

    queue = [
        WorkItem(file=RepoFile(path="one.bin", expected_size=4), status=FileStatus.MISSING),
        WorkItem(file=RepoFile(path="two.bin", expected_size=2), status=FileStatus.MISSING),
    ]
    with pytest.raises(OperationCancelledError):
        run_model_download(
            REPO,
            store=store,
            queue=queue,
            max_retries=0,
            select_path=lambda *_a, **_k: "http",
            transfer=transfer,
            sleep=lambda _s: None,
            should_cancel=lambda: flag["stop"],
        )
    assert done == ["one.bin"]


def test_update_passes_cancel_and_treats_cancel_as_normal_stop(
    store: DownloadStore, claims: TransferClaims
) -> None:
    seen: dict[str, Any] = {}

    def run_download(repo_id: str, **kw: Any) -> None:
        seen["should_cancel"] = kw.get("should_cancel")
        claims.request_cancel(repo_id)
        assert kw["should_cancel"]() is True
        raise OperationCancelledError("stopped")

    update_model(
        REPO,
        store=store,
        claims=claims,
        inventory=lambda *_a, **_k: [],
        run_download=run_download,
        background=False,
    )
    assert callable(seen["should_cancel"])
    assert not claims.is_busy(REPO)


# ---- routes and pages -------------------------------------------------------


def _client(store: DownloadStore, claims: TransferClaims) -> TestClient:
    return TestClient(
        create_app(
            store=store,
            claims=claims,
            run_download=lambda *a, **k: None,
            inventory=_inventory,
            background=False,
        )
    )


def test_verify_route_runs_and_status_reports_labels(
    store: DownloadStore, claims: TransferClaims, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verify_mod, "is_network_path", lambda _p: True)
    with _client(store, claims) as client:
        response = client.post(
            f"/models/{REPO}", data={"action": "verify"}, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/"
        payload = client.get("/api/status", params={"repo_id": REPO}).json()
    model = payload["models"][0]
    assert model["activity"] == "idle"
    assert model["verify_label"] == "verified"
    labels = {row["path"]: row["verify_label"] for row in payload["files"]}
    assert labels == {"model.safetensors": "verified", "config.json": "verified"}


def test_verify_route_refused_while_download_runs(
    store: DownloadStore, claims: TransferClaims
) -> None:
    claims.try_claim_download(REPO)
    with _client(store, claims) as client:
        response = client.post(
            f"/models/{REPO}", data={"action": "verify"}, follow_redirects=False
        )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/?error=")
    assert "transfer%20already%20active" in response.headers["location"]


def test_cancel_route_signals_claim_or_reports_nothing(
    store: DownloadStore, claims: TransferClaims
) -> None:
    with _client(store, claims) as client:
        idle = client.post(
            f"/models/{REPO}", data={"action": "cancel"}, follow_redirects=False
        )
        assert idle.headers["location"].startswith("/?error=")
        assert "error_title=Nothing%20to%20cancel" in idle.headers["location"]

        claims.try_claim_verify(REPO)
        busy = client.post(
            f"/models/{REPO}", data={"action": "cancel"}, follow_redirects=False
        )
        assert busy.headers["location"] == "/"
        assert claims.is_cancel_requested(REPO)
        status = client.get("/api/status").json()["models"][0]
        assert status["activity"] == "verify"


def test_list_page_shows_verify_modal_and_swaps_buttons(
    store: DownloadStore, claims: TransferClaims
) -> None:
    with _client(store, claims) as client:
        idle_html = client.get("/").text
        claims.try_claim_download(REPO)
        busy_html = client.get("/").text

    assert 'id="verify-model-modal"' in idle_html
    assert 'id="verify-model-form"' in idle_html
    assert 'name="action" value="verify"' in idle_html
    assert 'name="action" value="cancel"' in idle_html
    assert f'data-hf-verify-model="{REPO}"' in idle_html
    assert 'data-hf-verify-files="2"' in idle_html
    assert "data-hf-verify-estimate=\"Up to " in idle_html
    assert 'data-hf-show-when="download queued verify"' in idle_html
    assert 'data-hf-busy-label="Cancelling…"' in idle_html

    def _cancel_form(html: str) -> str:
        start = html.index('class="cancel-model-form')
        return html[start : html.index(">", start)]

    def _update_form(html: str) -> str:
        start = html.index('class="update-model-form')
        return html[start : html.index(">", start)]

    assert "hidden" in _cancel_form(idle_html)
    assert "hidden" not in _update_form(idle_html)
    assert "hidden" not in _cancel_form(busy_html)
    assert "hidden" in _update_form(busy_html)


def test_detail_panel_has_verify_column(
    store: DownloadStore, claims: TransferClaims
) -> None:
    with _client(store, claims) as client:
        panel = client.get(f"/models/{REPO}", params={"panel": "1"}).text
    assert "<th>Verify</th>" in panel
    assert 'data-hf-verify-file data-file-path="config.json"' in panel
    assert "update-model-form" not in panel
