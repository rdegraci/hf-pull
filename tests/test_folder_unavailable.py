"""Missing download drive: clear message, no writes under /Volumes, Verify stall log."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from hf_pull import server
from hf_pull.application import verify_model as vm
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.application.verify_model import StallWatch, VerifyProgress
from hf_pull.infrastructure import download_store as ds
from hf_pull.infrastructure.download_store import (
    DownloadFolderUnavailableError,
    DownloadStore,
    require_mounted,
    unmounted_volume,
)
from hf_pull.logging_setup import get_logger

MISSING = Path("/Volumes/hf-pull-test-missing-drive/local-llm-models")


@pytest.fixture
def hf_logs(caplog: pytest.LogCaptureFixture):
    logger = get_logger()
    propagate = logger.propagate
    logger.propagate = False
    logger.addHandler(caplog.handler)
    caplog.set_level(logging.INFO, logger="hf_pull")
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
        logger.propagate = propagate


def _messages(caplog: pytest.LogCaptureFixture, needle: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if needle in r.getMessage()]


# ---- no writes under an unmounted /Volumes/<name> ----------------------------


def test_unmounted_volume_only_applies_to_volumes_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ds.os.path, "ismount", lambda _p: False)
    assert unmounted_volume(MISSING) == Path("/Volumes/hf-pull-test-missing-drive")
    assert unmounted_volume(tmp_path / "models") is None
    assert unmounted_volume("/Volumes") is None

    monkeypatch.setattr(ds.os.path, "ismount", lambda _p: True)
    assert unmounted_volume(MISSING) is None


def test_store_refuses_unmounted_volume_without_mkdir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[Path] = []
    monkeypatch.setattr(ds.os.path, "ismount", lambda _p: False)
    monkeypatch.setattr(Path, "mkdir", lambda self, *a, **k: made.append(self))
    with pytest.raises(DownloadFolderUnavailableError) as info:
        DownloadStore(MISSING)
    assert made == []
    assert "not mounted" in str(info.value)
    assert isinstance(info.value, OSError)


def test_store_writes_stop_when_drive_drops_mid_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = DownloadStore(tmp_path)
    store.ensure_model("org/m")
    calls: list[str] = []

    def fake_require(path: Path | str) -> None:
        calls.append(str(path))
        raise DownloadFolderUnavailableError(Path(path), MISSING.parent)

    monkeypatch.setattr(ds, "require_mounted", fake_require)
    with pytest.raises(DownloadFolderUnavailableError):
        store.save_verify_record("org/m", {"state": "running"})
    with pytest.raises(DownloadFolderUnavailableError):
        store.write_sha256sums("org/m", [])
    assert len(calls) == 2


def test_require_mounted_passes_for_local_paths(tmp_path: Path) -> None:
    require_mounted(tmp_path / "anything")


# ---- clear message, logged once ----------------------------------------------


def _client(monkeypatch: pytest.MonkeyPatch, folder: dict[str, Path]) -> TestClient:
    monkeypatch.setattr(server, "_folder_availability", server._FolderAvailability())
    monkeypatch.setattr(
        server,
        "load_operator_config",
        lambda: SimpleNamespace(dest_dir=folder["path"]),
    )
    app = server.create_app(claims=TransferClaims(), background=False)
    return TestClient(app)


def test_api_status_returns_503_json_and_logs_once(
    monkeypatch: pytest.MonkeyPatch, hf_logs: pytest.LogCaptureFixture
) -> None:
    client = _client(monkeypatch, {"path": MISSING})
    for _ in range(3):
        response = client.get("/api/status")
        assert response.status_code == 503
        body = response.json()
        assert body["error"].startswith("Download folder not available")
        assert body["folder"] == str(MISSING)
    assert len(_messages(hf_logs, "download folder unavailable")) == 1
    assert not [r for r in hf_logs.records if r.exc_info]


def test_library_page_shows_reconnect_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch, {"path": MISSING})
    response = client.get("/")
    assert response.status_code == 503
    assert "Download folder not available" in response.text
    assert "Reconnect the drive" in response.text
    assert str(MISSING) in response.text


def test_available_again_is_logged_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    hf_logs: pytest.LogCaptureFixture,
) -> None:
    folder = {"path": MISSING}
    client = _client(monkeypatch, folder)
    assert client.get("/api/status").status_code == 503
    folder["path"] = tmp_path
    assert client.get("/api/status").status_code == 200
    assert client.get("/api/status").status_code == 200
    assert len(_messages(hf_logs, "download folder available again")) == 1


def test_cancel_works_while_folder_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claims = TransferClaims()
    claims.try_claim_verify("org/m")
    monkeypatch.setattr(server, "_folder_availability", server._FolderAvailability())
    monkeypatch.setattr(
        server, "load_operator_config", lambda: SimpleNamespace(dest_dir=MISSING)
    )
    client = TestClient(server.create_app(claims=claims, background=False))
    response = client.post(
        "/models/org/m", data={"action": "cancel"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert "error=" not in response.headers["location"]
    event = claims.cancel_event("org/m")
    assert event is not None and event.is_set()


# ---- Verify stall warning ----------------------------------------------------


def test_stall_watch_warns_once_then_logs_resume(
    hf_logs: pytest.LogCaptureFixture,
) -> None:
    clock = [0.0]
    progress = VerifyProgress(repo_id="org/m", total_bytes=100)
    progress.file_bytes["model-00028.safetensors"] = 10
    watch = StallWatch(progress, stall_seconds=120, monotonic=lambda: clock[0])

    clock[0] = 119
    watch.check()
    assert _messages(hf_logs, "verify stalled") == []

    clock[0] = 120
    watch.check()
    clock[0] = 300
    watch.check()
    stalled = _messages(hf_logs, "verify stalled")
    assert len(stalled) == 1
    assert "file=model-00028.safetensors" in stalled[0]
    assert "no progress for 120 s" in stalled[0]

    progress.done_bytes = 50
    clock[0] = 310
    watch.check()
    resumed = _messages(hf_logs, "verify resumed")
    assert len(resumed) == 1
    assert "after 310 s" in resumed[0]


def test_stall_watch_quiet_while_bytes_flow(
    hf_logs: pytest.LogCaptureFixture,
) -> None:
    clock = [0.0]
    progress = VerifyProgress(repo_id="org/m", total_bytes=1000)
    watch = StallWatch(progress, stall_seconds=120, monotonic=lambda: clock[0])
    for step in range(1, 20):
        clock[0] = step * 100
        progress.done_bytes = step
        watch.check()
    assert _messages(hf_logs, "verify stalled") == []
    assert _messages(hf_logs, "verify resumed") == []


def test_stall_watch_uses_module_default() -> None:
    progress = VerifyProgress(repo_id="org/m", total_bytes=1)
    watch = StallWatch(progress)
    assert watch._stall_seconds == vm.VERIFY_STALL_SECONDS == 120.0
