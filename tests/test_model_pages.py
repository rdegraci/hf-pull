"""ModelListPage / ModelDetailPage: list_models, get_model_detail, Jinja output."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader, select_autoescape

from hf_pull.application.create_model import create_model
from hf_pull.application.get_model_detail import get_model_detail
from hf_pull.application.list_models import (
    format_size_gb,
    list_models,
    size_label_for,
)
from hf_pull.application.run_model_download import reset_download_states
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.domain.path_policy import DEFAULT_SIZE_THRESHOLD_BYTES
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.server import create_app

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "hf_pull" / "web" / "templates"


@pytest.fixture(autouse=True)
def _clear_download_state() -> None:
    reset_download_states()
    yield
    reset_download_states()


@pytest.fixture
def store(tmp_path: Path) -> DownloadStore:
    return DownloadStore(tmp_path / "downloads")


@pytest.fixture
def claims() -> TransferClaims:
    return TransferClaims()


def _jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
    )


def _inventory_mixed(repo_id: str, **kwargs: Any) -> list[RepoFile]:
    del repo_id, kwargs
    return [
        RepoFile(path="config.json", expected_size=1000),
        RepoFile(path="weights/model.safetensors", expected_size=2_500_000_000),
        RepoFile(
            path="shards/huge.bin",
            expected_size=DEFAULT_SIZE_THRESHOLD_BYTES,
        ),
    ]


def test_format_size_gb_uses_decimal_gigabytes_to_three_places() -> None:
    assert format_size_gb(0) == "0.000 GB"
    assert format_size_gb(1_000_000_000) == "1.000 GB"
    assert format_size_gb(115_342_000_000) == "115.342 GB"
    assert " downloading" not in format_size_gb(115_342_000_000)


def test_size_label_appends_downloading_only_while_active() -> None:
    idle = size_label_for("org/m", 115_342_000_000, active=False)
    active = size_label_for("org/m", 115_342_000_000, active=True)
    assert idle == "115.342 GB"
    assert active == "115.342 GB downloading"
    assert idle.count(" downloading") == 0
    assert active.count(" downloading") == 1


def test_list_models_reads_persistent_rows_and_on_disk_size(
    store: DownloadStore,
    claims: TransferClaims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_model(
        "org/alpha",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    create_model(
        "org/beta",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    (store.model_dir("org/alpha") / "a.bin").write_bytes(b"hello")

    real_local_size = store.local_size

    def sized_local_size(repo_id: str) -> int:
        if repo_id == "org/alpha":
            return 1_500_000_000
        return real_local_size(repo_id)

    monkeypatch.setattr(store, "local_size", sized_local_size)

    rows = list_models(store=store, claims=claims)
    assert [row["repo_id"] for row in rows] == ["org/alpha", "org/beta"]
    alpha = rows[0]
    assert alpha["size_bytes"] == 1_500_000_000
    assert alpha["size_label"] == "1.500 GB"
    assert alpha["active"] is False
    assert " downloading" not in alpha["size_label"]
    assert rows[1]["size_label"] == "0.000 GB"


def test_list_models_marks_active_download_in_size_label(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    create_model(
        "org/busy",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    claims.try_claim_download("org/busy")
    try:
        rows = list_models(store=store, claims=claims)
        assert len(rows) == 1
        assert rows[0]["active"] is True
        assert rows[0]["size_label"] == "0.000 GB downloading"
    finally:
        claims.release("org/busy")


def test_get_model_detail_file_fields_and_path_policy(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    create_model(
        "org/detail",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    model_dir = store.model_dir("org/detail")
    (model_dir / "config.json").write_bytes(b"x" * 1000)
    (model_dir / "weights").mkdir(parents=True)
    (model_dir / "weights" / "model.safetensors").write_bytes(b"partial")

    detail = get_model_detail(
        "org/detail",
        store=store,
        claims=claims,
        inventory=_inventory_mixed,
        verify=lambda **kwargs: kwargs["path"].name == "config.json",
    )

    assert detail["repo_id"] == "org/detail"
    assert detail["size_label"].endswith("GB")
    assert " downloading" not in detail["size_label"]
    by_path = {row["path"]: row for row in detail["files"]}
    assert set(by_path) == {
        "config.json",
        "weights/model.safetensors",
        "shards/huge.bin",
    }

    done = by_path["config.json"]
    assert done["status"] == "complete"
    assert done["expected_size_label"] == "0.000 GB"
    assert done["progress_label"] == "100 %"
    assert done["retry_count"] == 0

    partial = by_path["weights/model.safetensors"]
    assert partial["status"] == "incomplete"
    assert partial["transfer_path"] == "http"
    assert partial["expected_size_label"] == "2.500 GB"
    assert partial["retry_count"] == 0
    assert "%" in partial["progress_label"]

    huge = by_path["shards/huge.bin"]
    assert huge["status"] == "missing"
    assert huge["transfer_path"] == "large_file"
    assert huge["progress_label"] == "0 %"
    assert huge["retry_count"] == 0


def test_jinja_model_list_escapes_repo_names_and_exposes_status_targets(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    nasty = 'org/<script>alert(1)</script>"onclick="'
    store.ensure_model(nasty)
    rows = list_models(store=store, claims=claims)
    html = _jinja_env().get_template("model_list.html").render(models=rows)

    assert 'id="create-model-form"' in html
    assert 'name="repo_id"' in html
    assert 'data-hf-status-root' in html
    assert 'data-hf-status-url="/api/status"' in html
    assert "data-hf-size" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert 'data-repo-id="' in html


def test_jinja_model_detail_escapes_paths_and_shows_file_columns(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    create_model(
        "org/escape",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )

    evil_path = 'weights/<img src=x onerror=alert(1)>.bin'

    def inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        del repo_id, kwargs
        return [RepoFile(path=evil_path, expected_size=50_000_000)]

    detail = get_model_detail(
        "org/escape",
        store=store,
        claims=claims,
        inventory=inventory,
    )
    html = (
        _jinja_env()
        .get_template("model_detail.html")
        .render(
            repo_id=detail["repo_id"],
            files=detail["files"],
            model=detail,
        )
    )

    assert 'id="update-model-form"' in html
    assert 'id="delete-model-form"' in html
    assert 'name="action" value="update"' in html
    assert 'name="action" value="delete"' in html
    assert 'name="confirmed" value="true"' in html
    assert "confirm(" in html
    assert "data-hf-progress" in html
    assert "data-hf-size" in html
    assert "0.050 GB" in html
    assert "http" in html
    assert "missing" in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html


def test_server_renders_list_and_detail_from_temp_store(
    store: DownloadStore,
    claims: TransferClaims,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_model(
        "org/page",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
        inventory=_inventory_mixed,
    )
    (store.model_dir("org/page") / "blob.bin").write_bytes(b"hello-page")
    monkeypatch.setattr(store, "local_size", lambda repo_id: 2_000_000_000)

    with TestClient(
        create_app(
            store=store,
            claims=claims,
            run_download=lambda *a, **k: None,
            inventory=_inventory_mixed,
            background=False,
        )
    ) as client:
        listing = client.get("/")
        assert listing.status_code == 200
        assert "Create" in listing.text
        assert "org/page" in listing.text
        assert "2.000 GB" in listing.text
        assert " downloading" not in listing.text
        assert "data-hf-size" in listing.text
        assert "/static/app.css" in listing.text

        detail = client.get("/models/org/page")
        assert detail.status_code == 200
        assert "org/page" in detail.text
        assert "config.json" in detail.text
        assert "weights/model.safetensors" in detail.text
        assert "shards/huge.bin" in detail.text
        assert "Transfer path" in detail.text
        assert "large_file" in detail.text
        assert "http" in detail.text
        assert 'id="update-model-form"' in detail.text
        assert 'id="delete-model-form"' in detail.text
        assert "data-hf-progress" in detail.text
