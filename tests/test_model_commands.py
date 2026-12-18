"""create_model / update_model / delete_model: durable rows, resume, claims."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hf_pull.application.create_model import create_model
from hf_pull.application.delete_model import delete_model
from hf_pull.application.transfer_claims import (
    DeleteInProgressError,
    DeleteNotConfirmedError,
    ModelBusyError,
    ModelNotFoundError,
    TransferClaims,
)
from hf_pull.application.update_model import update_model
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.download_store import DownloadStore


def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met before timeout")


def test_create_persists_row_before_background_download(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    gate = threading.Event()
    started = threading.Event()
    calls: list[str] = []

    def run_download(repo_id: str, **kwargs: Any) -> None:
        del kwargs
        calls.append(repo_id)
        started.set()
        assert gate.wait(timeout=2.0)

    repo = create_model(
        "org/model-a",
        store=store,
        run_download=run_download,
        claims=claims,
        background=True,
    )

    assert repo.repo_id == "org/model-a"
    assert store.has_model("org/model-a")
    assert store.model_dir("org/model-a").is_dir()
    assert claims.is_busy("org/model-a")

    _wait_until(started.is_set)
    assert calls == ["org/model-a"]

    gate.set()
    _wait_until(lambda: not claims.is_busy("org/model-a"))


def test_create_passes_inventory_and_reconcile_into_download(
    tmp_path: Path,
) -> None:
    """Create must wire Hub inventory/reconcile so the default runner can work."""
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    seen: dict[str, Any] = {}

    def run_download(repo_id: str, **kwargs: Any) -> None:
        del repo_id
        seen["inventory"] = kwargs.get("inventory")
        seen["reconcile"] = kwargs.get("reconcile")
        seen["build_queue"] = kwargs.get("build_queue")

    create_model(
        "org/wired",
        store=store,
        run_download=run_download,
        claims=claims,
        background=False,
    )

    assert callable(seen.get("inventory"))
    assert callable(seen.get("reconcile"))
    assert callable(seen.get("build_queue"))


def test_create_default_runner_shows_active_until_done(tmp_path: Path) -> None:
    from hf_pull.application.list_models import list_models
    from hf_pull.application.run_model_download import (
        is_download_active,
        reset_download_states,
    )
    from hf_pull.domain.file_status import FileStatus as FS
    from hf_pull.domain.work_item import WorkItem

    reset_download_states()
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    gate = threading.Event()
    started = threading.Event()

    def inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        del repo_id, kwargs
        return [RepoFile(path="a.bin", expected_size=4)]

    def reconcile(repo_id: str, hub_files: list[Any], **kwargs: Any) -> list[WorkItem]:
        del repo_id, kwargs
        return [
            WorkItem(file=hub_files[0], status=FS.MISSING, local_size=0),
        ]

    def transfer_one_file(**kwargs: Any) -> Path:
        started.set()
        assert gate.wait(timeout=2.0)
        destination = Path(kwargs["destination"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"abcd")
        return destination

    create_model(
        "org/active",
        store=store,
        claims=claims,
        inventory=inventory,
        reconcile=reconcile,
        background=True,
        transfer=transfer_one_file,
        verify=lambda **kwargs: True,
        publish=lambda staged, final: Path(staged).replace(Path(final)),
    )

    _wait_until(started.is_set)
    assert claims.is_busy("org/active")
    assert is_download_active("org/active")
    rows = list_models(store=store, claims=claims)
    assert rows[0]["active"] is True
    assert rows[0]["size_label"].endswith(" downloading")

    gate.set()
    _wait_until(lambda: not claims.is_busy("org/active"))
    assert is_download_active("org/active") is False
    reset_download_states()


def test_update_fresh_service_instance_fetches_only_gaps(tmp_path: Path) -> None:
    dest = tmp_path / "downloads"
    store = DownloadStore(dest)
    create_claims = TransferClaims()

    create_model(
        "org/resume",
        store=store,
        run_download=lambda *a, **k: None,
        claims=create_claims,
        background=False,
    )

    # Simulate server restart: new claims coordinator, same durable store.
    fresh_store = DownloadStore(dest)
    fresh_claims = TransferClaims()
    assert fresh_store.has_model("org/resume")

    inventory = [
        RepoFile(path="done.bin", expected_size=10),
        RepoFile(path="gap.bin", expected_size=100),
    ]
    model_dir = fresh_store.model_dir("org/resume")
    (model_dir / "done.bin").write_bytes(b"0123456789")

    seen_queues: list[list[str]] = []

    def inventory_fn(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        del repo_id, kwargs
        return list(inventory)

    download_kwargs: list[dict[str, Any]] = []

    def run_download(repo_id: str, **kwargs: Any) -> None:
        del repo_id
        download_kwargs.append(dict(kwargs))
        queue = kwargs.get("queue") or []
        seen_queues.append([item.file.path for item in queue])

    result = update_model(
        "org/resume",
        store=fresh_store,
        inventory=inventory_fn,
        run_download=run_download,
        claims=fresh_claims,
        background=False,
        verify=lambda **kwargs: kwargs["path"].name == "done.bin",
    )

    assert [item.file.path for item in result["queue"]] == ["gap.bin"]
    assert seen_queues == [["gap.bin"]]
    assert all(item.status is not FileStatus.COMPLETE for item in result["queue"])
    assert download_kwargs and "reconciled" not in download_kwargs[0]


def test_delete_unconfirmed_leaves_model(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    create_model(
        "org/keep",
        store=store,
        run_download=lambda *a, **k: None,
        claims=claims,
        background=False,
    )

    with pytest.raises(DeleteNotConfirmedError):
        delete_model("org/keep", store=store, claims=claims, confirmed=False)

    assert store.has_model("org/keep")
    assert store.model_dir("org/keep").is_dir()


def test_delete_confirmed_removes_only_selected_model(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    for repo_id in ("org/keep", "org/drop"):
        create_model(
            repo_id,
            store=store,
            run_download=lambda *a, **k: None,
            claims=claims,
            background=False,
        )

    delete_model("org/drop", store=store, claims=claims, confirmed=True)

    assert store.has_model("org/keep")
    assert not store.has_model("org/drop")
    assert store.model_dir("org/keep").is_dir()
    assert not store.model_dir("org/drop").exists()


def test_delete_rejects_while_download_claimed(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    gate = threading.Event()
    started = threading.Event()

    def run_download(repo_id: str, **kwargs: Any) -> None:
        del repo_id, kwargs
        started.set()
        assert gate.wait(timeout=2.0)

    create_model(
        "org/busy",
        store=store,
        run_download=run_download,
        claims=claims,
        background=True,
    )
    _wait_until(started.is_set)

    with pytest.raises(ModelBusyError):
        delete_model("org/busy", store=store, claims=claims, confirmed=True)

    assert store.has_model("org/busy")
    gate.set()
    _wait_until(lambda: not claims.is_busy("org/busy"))


def test_update_delete_race_blocks_update_during_delete(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    create_model(
        "org/race",
        store=store,
        run_download=lambda *a, **k: None,
        claims=claims,
        background=False,
    )

    delete_started = threading.Event()
    delete_release = threading.Event()
    delete_done = threading.Event()
    errors: list[BaseException] = []

    def slow_remove(repo_id: str) -> None:
        delete_started.set()
        assert delete_release.wait(timeout=2.0)
        DownloadStore.remove_model(store, repo_id)

    store_proxy = _RemoveGateStore(store, slow_remove)

    def do_delete() -> None:
        try:
            delete_model(
                "org/race",
                store=store_proxy,
                claims=claims,
                confirmed=True,
            )
        except BaseException as exc:  # noqa: BLE001 — collect for assertion
            errors.append(exc)
        finally:
            delete_done.set()

    thread = threading.Thread(target=do_delete, daemon=True)
    thread.start()
    _wait_until(delete_started.is_set)
    assert claims.is_busy("org/race")

    with pytest.raises(DeleteInProgressError):
        update_model(
            "org/race",
            store=store,
            inventory=lambda *a, **k: [],
            run_download=lambda *a, **k: None,
            claims=claims,
            background=False,
        )

    delete_release.set()
    _wait_until(delete_done.is_set)
    thread.join(timeout=2.0)
    assert errors == []
    assert not store.has_model("org/race")


def test_update_missing_model_raises(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    with pytest.raises(ModelNotFoundError):
        update_model(
            "org/missing",
            store=store,
            claims=TransferClaims(),
            background=False,
            inventory=lambda *a, **k: [],
            run_download=lambda *a, **k: None,
        )


def test_update_rejects_model_deleted_before_claim(tmp_path: Path) -> None:
    """Update must re-check membership under its claim after Delete finishes.

    If membership were checked before claim acquisition, Delete could remove
    the model between those steps and Update would still inventory/download.
    """
    store = DownloadStore(tmp_path / "downloads")
    inner_claims = TransferClaims()
    create_model(
        "org/stale",
        store=store,
        run_download=lambda *a, **k: None,
        claims=inner_claims,
        background=False,
    )

    about_to_claim = threading.Event()
    delete_done = threading.Event()
    inventory_calls: list[str] = []
    download_calls: list[str] = []
    update_errors: list[BaseException] = []
    update_finished = threading.Event()

    class _ClaimGate:
        """Pause Update in try_claim_download until Delete has completed."""

        def try_claim_download(self, repo_id: str) -> None:
            about_to_claim.set()
            assert delete_done.wait(timeout=2.0)
            inner_claims.try_claim_download(repo_id)

        def release(self, repo_id: str) -> None:
            inner_claims.release(repo_id)

        def is_busy(self, repo_id: str) -> bool:
            return inner_claims.is_busy(repo_id)

    def inventory_fn(repo_id: str, **kwargs: Any) -> list[Any]:
        del kwargs
        inventory_calls.append(repo_id)
        return []

    def run_download(repo_id: str, **kwargs: Any) -> None:
        del kwargs
        download_calls.append(repo_id)

    def do_update() -> None:
        try:
            update_model(
                "org/stale",
                store=store,
                inventory=inventory_fn,
                run_download=run_download,
                claims=_ClaimGate(),  # type: ignore[arg-type]
                background=False,
            )
        except BaseException as exc:  # noqa: BLE001 — collect for assertion
            update_errors.append(exc)
        finally:
            update_finished.set()

    thread = threading.Thread(target=do_update, daemon=True)
    thread.start()
    _wait_until(about_to_claim.is_set)

    delete_model(
        "org/stale",
        store=store,
        claims=inner_claims,
        confirmed=True,
    )
    assert not store.has_model("org/stale")
    delete_done.set()

    _wait_until(update_finished.is_set)
    thread.join(timeout=2.0)

    assert len(update_errors) == 1
    assert isinstance(update_errors[0], ModelNotFoundError)
    assert inventory_calls == []
    assert download_calls == []
    assert not inner_claims.is_busy("org/stale")


def test_create_requires_store() -> None:
    with pytest.raises(TypeError):
        create_model("org/model")  # type: ignore[call-arg]


def test_create_rejected_by_delete_claim_writes_nothing(tmp_path: Path) -> None:
    """Create must claim before ensure_model so a held delete claim leaves no row.

    If ensure_model ran first, Create could re-register a row and folder while
    Delete still held the exclusive claim and was about to remove the folder.
    """
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    create_model(
        "org/race-create",
        store=store,
        run_download=lambda *a, **k: None,
        claims=claims,
        background=False,
    )

    # Simulate Delete holding its claim after removing the library row but
    # before (or without) removing the folder — Create must not re-register.
    store.remove_model("org/race-create")
    assert not store.has_model("org/race-create")
    claims.try_claim_delete("org/race-create")

    with pytest.raises(DeleteInProgressError):
        create_model(
            "org/race-create",
            store=store,
            run_download=lambda *a, **k: None,
            claims=claims,
            background=False,
        )

    assert not store.has_model("org/race-create")
    assert not store.model_dir("org/race-create").exists()
    assert claims.claim_kind("org/race-create") is not None
    claims.release("org/race-create")



class _RemoveGateStore:
    """DownloadStore stand-in that stalls inside remove_model for race tests."""

    def __init__(self, inner: DownloadStore, remove_fn: Any) -> None:
        self._inner = inner
        self._remove_fn = remove_fn

    def has_model(self, repo_id: str) -> bool:
        return self._inner.has_model(repo_id)

    def model_dir(self, repo_id: str) -> Path:
        return self._inner.model_dir(repo_id)

    def ensure_model(self, repo_id: str) -> Any:
        return self._inner.ensure_model(repo_id)

    def remove_model(self, repo_id: str) -> None:
        self._remove_fn(repo_id)

    def inspect_file(self, repo_id: str, relative_path: str) -> dict[str, Any]:
        return self._inner.inspect_file(repo_id, relative_path)
