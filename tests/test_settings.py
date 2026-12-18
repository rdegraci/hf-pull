"""Settings page: get/update knobs, persist config.yaml / .env, no token echo."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from hf_pull.application.get_settings import get_settings
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.application.update_settings import update_settings
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.paths import ensure_app_dir, load_operator_config
from hf_pull.server import create_app


@pytest.fixture
def app_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "app"
    monkeypatch.setattr("hf_pull.paths.get_app_dir", lambda: root)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    ensure_app_dir()
    return root


@pytest.fixture
def client(app_dir: Path, tmp_path: Path) -> TestClient:
    del app_dir
    store = DownloadStore(tmp_path / "downloads")
    return TestClient(
        create_app(
            store=store,
            claims=TransferClaims(),
            run_download=lambda *a, **k: None,
            inventory=lambda *a, **k: [],
            background=False,
        )
    )


def test_get_settings_omits_token_value(app_dir: Path) -> None:
    (app_dir / ".env").write_text("HF_TOKEN=super-secret\n", encoding="utf-8")
    settings = get_settings(app_dir=app_dir)
    assert settings["hf_token_set"] is True
    assert "hf_token" not in settings
    assert "super-secret" not in str(settings)
    assert settings["dest_dir"] == ""
    assert settings["dest_dir_resolved"] == str((app_dir / "downloads").resolve())


def test_update_settings_writes_dest_dir_and_knobs(app_dir: Path, tmp_path: Path) -> None:
    dest = tmp_path / "models-lib"
    result = update_settings(
        host="127.0.0.1",
        port=3067,
        dest_dir=str(dest),
        max_retries=2,
        chunk_bytes=4096,
        size_threshold_bytes=1000,
        hang_timeout_seconds=45,
        hash_verify=True,
        hf_token="new-token",
        app_dir=app_dir,
    )
    assert result["port"] == 3067
    assert result["dest_dir"] == str(dest)
    assert result["dest_dir_resolved"] == str(dest.resolve())
    assert result["max_retries"] == 2
    assert result["hash_verify"] is True
    assert result["hf_token_set"] is True

    loaded = load_operator_config(app_dir)
    assert loaded.port == 3067
    assert loaded.dest_dir == dest.resolve()
    assert loaded.hf_token == "new-token"

    raw = yaml.safe_load((app_dir / "config.yaml").read_text(encoding="utf-8"))
    assert raw["download"]["dest_dir"] == str(dest)


def test_update_settings_empty_token_keeps_existing(app_dir: Path) -> None:
    (app_dir / ".env").write_text("HF_TOKEN=keep-me\n", encoding="utf-8")
    update_settings(
        host="127.0.0.1",
        port=3066,
        dest_dir="",
        max_retries=5,
        chunk_bytes=8388608,
        size_threshold_bytes=1000,
        hang_timeout_seconds=120,
        hash_verify=False,
        hf_token="",
        app_dir=app_dir,
    )
    assert load_operator_config(app_dir).hf_token == "keep-me"


def test_update_settings_clear_token(app_dir: Path) -> None:
    (app_dir / ".env").write_text("HF_TOKEN=wipe-me\n", encoding="utf-8")
    update_settings(
        host="127.0.0.1",
        port=3066,
        dest_dir="",
        max_retries=5,
        chunk_bytes=8388608,
        size_threshold_bytes=1000,
        hang_timeout_seconds=120,
        hash_verify=False,
        clear_hf_token=True,
        app_dir=app_dir,
    )
    assert load_operator_config(app_dir).hf_token is None
    assert "HF_TOKEN=" in (app_dir / ".env").read_text(encoding="utf-8")


def test_settings_page_get_and_save(client: TestClient, app_dir: Path, tmp_path: Path) -> None:
    page = client.get("/settings")
    assert page.status_code == 200
    assert "Download directory" in page.text
    assert "Settings" in page.text
    assert 'data-bs-theme="dark"' in page.text
    assert 'class="navbar' in page.text
    assert 'navbar-brand' in page.text
    assert 'href="/"' in page.text
    assert 'aria-current="page"' in page.text
    assert "super-secret" not in page.text

    dest = tmp_path / "from-ui"
    response = client.post(
        "/settings",
        data={
            "host": "127.0.0.1",
            "port": "3066",
            "dest_dir": str(dest),
            "max_retries": "3",
            "chunk_bytes": "1024",
            "size_threshold_bytes": "2000",
            "hang_timeout_seconds": "90",
            "hash_verify": "true",
            "hf_token": "ui-token",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings?saved=1"

    loaded = load_operator_config(app_dir)
    assert loaded.dest_dir == dest.resolve()
    assert loaded.max_retries == 3
    assert loaded.hash_verify is True
    assert loaded.hf_token == "ui-token"

    saved = client.get("/settings?saved=1")
    assert saved.status_code == 200
    assert "Settings saved" in saved.text
    assert "ui-token" not in saved.text


def test_settings_page_validation_error(client: TestClient) -> None:
    response = client.post(
        "/settings",
        data={
            "host": "127.0.0.1",
            "port": "0",
            "dest_dir": "",
            "max_retries": "5",
            "chunk_bytes": "1024",
            "size_threshold_bytes": "2000",
            "hang_timeout_seconds": "90",
        },
    )
    assert response.status_code == 400
    assert "port" in response.text.lower()


def test_model_list_links_to_settings(client: TestClient) -> None:
    home = client.get("/")
    assert home.status_code == 200
    assert 'class="navbar' in home.text
    assert 'href="/settings"' in home.text
    assert "Models" in home.text
