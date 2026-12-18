"""UI wiring smoke: pages, assets, CRUD, status, CLI — no live Hub/Uvicorn/launchd."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.cli import main
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.server import create_app


@pytest.fixture
def app_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "app"
    monkeypatch.setattr("hf_pull.paths.get_app_dir", lambda: root)
    return root


@pytest.fixture
def store(tmp_path: Path) -> DownloadStore:
    return DownloadStore(tmp_path / "downloads")


@pytest.fixture
def claims() -> TransferClaims:
    return TransferClaims()


def _inventory_two_files(repo_id: str, **kwargs: Any) -> list[RepoFile]:
    del repo_id, kwargs
    return [
        RepoFile(path="done.bin", expected_size=10),
        RepoFile(path="gap.bin", expected_size=100),
    ]


def _make_client(
    store: DownloadStore,
    claims: TransferClaims,
    *,
    run_download: Any = None,
    inventory: Any = None,
) -> TestClient:
    def _noop_download(repo_id: str, **kwargs: Any) -> None:
        del repo_id, kwargs

    return TestClient(
        create_app(
            store=store,
            claims=claims,
            run_download=run_download or _noop_download,
            inventory=inventory or (lambda *a, **k: []),
            background=False,
        )
    )


def test_pages_and_vendor_assets_load(store: DownloadStore, claims: TransferClaims) -> None:
    with _make_client(store, claims) as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "Model library" in home.text
        assert 'id="create-model-button"' in home.text
        assert 'id="create-model-modal"' in home.text
        assert "/vendor/bootstrap/css/bootstrap.min.css" in home.text
        assert "/static/app.js" in home.text

        css = client.get("/vendor/bootstrap/css/bootstrap.min.css")
        assert css.status_code == 200
        assert b"Bootstrap" in css.content or len(css.content) > 1000

        js_vendor = client.get("/vendor/bootstrap/js/bootstrap.min.js")
        assert js_vendor.status_code == 200

        app_js = client.get("/static/app.js")
        assert app_js.status_code == 200
        assert "function statusPoller" in app_js.text

        app_css = client.get("/static/app.css")
        assert app_css.status_code == 200


def test_create_detail_status_update_gaps_and_confirmed_delete(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    seen_queues: list[list[str]] = []

    def run_download(repo_id: str, **kwargs: Any) -> None:
        queue = kwargs.get("queue")
        if queue is not None:
            seen_queues.append([item.file.path for item in queue])

    with _make_client(
        store,
        claims,
        run_download=run_download,
        inventory=_inventory_two_files,
    ) as client:
        created = client.post(
            "/models",
            data={"repo_id": "org/smoke"},
            follow_redirects=False,
        )
        assert created.status_code == 303
        assert created.headers["location"] == "/"
        assert store.has_model("org/smoke")

        detail = client.get("/models/org/smoke")
        assert detail.status_code == 200
        assert "org/smoke" in detail.text
        assert "done.bin" in detail.text
        assert "gap.bin" in detail.text

        panel = client.get("/models/org/smoke", params={"panel": "1"})
        assert panel.status_code == 200
        assert "navbar" not in panel.text
        assert "update-model-form" not in panel.text
        assert "delete-model-form" not in panel.text
        assert "done.bin" in panel.text
        assert "gap.bin" in panel.text

        home = client.get("/")
        assert home.status_code == 200
        assert 'id="model-detail-modal"' in home.text
        assert 'data-hf-open-model="org/smoke"' in home.text
        assert 'class="update-model-form' in home.text
        assert 'class="delete-model-form' in home.text
        assert 'action="/models/org/smoke"' in home.text

        status = client.get("/api/status")
        assert status.status_code == 200
        payload = status.json()
        assert any(row["repo_id"] == "org/smoke" for row in payload["models"])
        assert "size_label" in payload["models"][0]

        detail_status = client.get("/api/status", params={"repo_id": "org/smoke"})
        assert detail_status.status_code == 200
        files = detail_status.json()["files"]
        paths = {row["path"] for row in files}
        assert paths == {"done.bin", "gap.bin"}
        assert all("progress_label" in row for row in files)

        # Mark done.bin complete on disk; Update must queue only the gap.
        model_dir = store.model_dir("org/smoke")
        (model_dir / "done.bin").write_bytes(b"0123456789")
        updated = client.post(
            "/models/org/smoke",
            data={"action": "update"},
            follow_redirects=False,
        )
        assert updated.status_code == 303
        assert updated.headers["location"] == "/"
        assert seen_queues[-1] == ["gap.bin"]

        # Destructive commands stay off GET.
        bad_get = client.get("/models")
        assert bad_get.status_code == 405

        rejected = client.post(
            "/models/org/smoke",
            data={"action": "delete", "confirmed": "false"},
            follow_redirects=False,
        )
        assert rejected.status_code == 303
        assert rejected.headers["location"].startswith("/?")
        assert "error=" in rejected.headers["location"]
        assert store.has_model("org/smoke")

        deleted = client.post(
            "/models/org/smoke",
            data={"action": "delete"},
            follow_redirects=False,
        )
        assert deleted.status_code == 303
        assert deleted.headers["location"] == "/"
        assert not store.has_model("org/smoke")

        # Detail GET after delete must not dump JSON — send operator home.
        missing = client.get(
            "/models/org/smoke",
            follow_redirects=False,
        )
        assert missing.status_code == 303
        assert missing.headers["location"] == "/"


def test_create_storage_error_shows_error_modal(
    store: DownloadStore,
    claims: TransferClaims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _denied(repo_id: str) -> None:
        raise PermissionError(1, "Operation not permitted", "/denied/.lib.tmp")

    monkeypatch.setattr(store, "ensure_model", _denied)
    with _make_client(store, claims) as client:
        response = client.post(
            "/models",
            data={"repo_id": "org/denied"},
            follow_redirects=False,
        )
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/?error=")
    assert "Operation%20not%20permitted" in location
    assert "error_title=Storage%20error" in location
    assert not claims.is_busy("org/denied")


def test_cross_origin_post_rejected(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    with _make_client(store, claims) as client:
        response = client.post(
            "/models",
            data={"repo_id": "org/x"},
            headers={"Origin": "https://evil.example"},
            follow_redirects=False,
        )
        assert response.status_code == 403
        assert not store.has_model("org/x")


def test_cli_dispatch_and_show_config_skips_session_log(
    app_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--show-config"]) == 0
    out = capsys.readouterr().out.strip()
    assert str(app_dir) == out
    assert not list((app_dir / "logs").glob("session-*.log"))

    assert main([]) == 0
    err = capsys.readouterr().err
    assert "Log file:" in err
    assert list((app_dir / "logs").glob("session-*.log"))


def test_cli_daemon_help_lists_lifecycle(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["daemon", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for name in (
        "install",
        "uninstall",
        "start",
        "stop",
        "restart",
        "status",
        "run",
    ):
        assert name in out


def test_update_fetches_only_gaps_via_application_contract(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    """Update through the wired app uses reconcile + largest-first gaps only."""
    from hf_pull.application.create_model import create_model
    from hf_pull.application.update_model import update_model

    create_model(
        "org/gaps",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    (store.model_dir("org/gaps") / "done.bin").write_bytes(b"0123456789")

    result = update_model(
        "org/gaps",
        store=store,
        claims=claims,
        inventory=_inventory_two_files,
        run_download=lambda *a, **k: None,
        background=False,
        verify=lambda **kwargs: kwargs["path"].name == "done.bin",
    )
    assert [item.file.path for item in result["queue"]] == ["gap.bin"]
    assert all(item.status is not FileStatus.COMPLETE for item in result["queue"])


def test_status_completes_while_update_blocked_in_inventory(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    """Update inventory must not stall concurrent StatusPoller requests.

    Holds the Update command inside inventory on a worker thread and asserts
    ``GET /api/status`` still returns while that hold is active. Sync route
    handlers (thread-pooled) are required; an async handler that called
    inventory inline would block the event loop and fail this check.
    """
    entered = threading.Event()
    release = threading.Event()

    def blocking_inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        del kwargs
        entered.set()
        if not release.wait(timeout=15.0):
            raise TimeoutError(f"inventory hold never released for {repo_id!r}")
        return [RepoFile(path="shard.bin", expected_size=50)]

    def _noop_download(repo_id: str, **kwargs: Any) -> None:
        del repo_id, kwargs

    store.ensure_model("org/block")
    app = create_app(
        store=store,
        claims=claims,
        run_download=_noop_download,
        inventory=blocking_inventory,
        background=True,
    )

    async def _exercise() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            update_task = asyncio.create_task(
                client.post(
                    "/models/org/block",
                    data={"action": "update"},
                    follow_redirects=False,
                )
            )
            assert await asyncio.to_thread(entered.wait, 5.0), (
                "update never entered inventory"
            )

            t0 = time.monotonic()
            status_response = await asyncio.wait_for(
                client.get("/api/status"),
                timeout=2.0,
            )
            elapsed = time.monotonic() - t0

            release.set()
            update_response = await asyncio.wait_for(update_task, timeout=15.0)

            assert status_response.status_code == 200
            assert elapsed < 2.0
            assert update_response.status_code == 303
            assert update_response.headers["location"] == "/"

    asyncio.run(_exercise())
