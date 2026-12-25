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
from hf_pull.application import run_model_download as run_model_download_mod
from hf_pull.application.run_model_download import (
    FileAttemptState,
    ModelDownloadState,
    reset_download_states,
)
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


class _FakeURL:
    def __init__(self, path: str) -> None:
        self.path = path


class _FakeRequest:
    def __init__(self, path: str = "/") -> None:
        self.url = _FakeURL(path)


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


def _seed_file_outcome(
    repo_id: str,
    relative_path: str,
    *,
    expected_size: int,
    outcome: str,
    progress_bytes: int = 0,
    retry_count: int = 0,
    transfer_path: str | None = "http",
) -> None:
    """Inject a prior runner attempt outcome into in-process download state."""
    state = ModelDownloadState(repo_id=repo_id, active=False)
    state.files[relative_path] = FileAttemptState(
        relative_path=relative_path,
        expected_size=expected_size,
        transfer_path=transfer_path,
        progress_bytes=progress_bytes,
        retry_count=retry_count,
        outcome=outcome,
    )
    run_model_download_mod._download_states[repo_id] = state


def test_format_size_gb_picks_kb_mb_or_gb() -> None:
    assert format_size_gb(0) == "0.000 KB"
    assert format_size_gb(512) == "0.512 KB"
    assert format_size_gb(999_999) == "999.999 KB"
    assert format_size_gb(1_000_000) == "1.000 MB"
    assert format_size_gb(50_000_000) == "50.000 MB"
    assert format_size_gb(999_999_000) == "999.999 MB"
    assert format_size_gb(1_000_000_000) == "1.000 GB"
    assert format_size_gb(115_342_000_000) == "115.342 GB"
    assert " downloading" not in format_size_gb(115_342_000_000)


def test_size_label_appends_downloading_only_while_active() -> None:
    idle = size_label_for("org/m", 115_342_000_000, active=False)
    active = size_label_for("org/m", 115_342_000_000, active=True)
    assert idle == "115.342 GB"
    assert active == "115.342 GB downloading"
    assert size_label_for("org/m", 2_500_000, active=True) == (
        "2.500 MB downloading"
    )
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

    real_local_usage = store.local_usage

    def sized_local_usage(repo_id: str) -> tuple[int, int]:
        if repo_id == "org/alpha":
            return 1_500_000_000, 1
        return real_local_usage(repo_id)

    monkeypatch.setattr(store, "local_usage", sized_local_usage)

    rows = list_models(store=store, claims=claims)
    assert [row["repo_id"] for row in rows] == ["org/alpha", "org/beta"]
    alpha = rows[0]
    assert alpha["size_bytes"] == 1_500_000_000
    assert alpha["size_label"] == "1.500 GB"
    assert alpha["active"] is False
    assert " downloading" not in alpha["size_label"]
    assert rows[1]["size_label"] == "0.000 KB"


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
        assert rows[0]["size_label"] == "0.000 KB downloading"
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
    assert detail["size_label"].endswith(("KB", "MB", "GB"))
    assert " downloading" not in detail["size_label"]
    by_path = {row["path"]: row for row in detail["files"]}
    assert set(by_path) == {
        "config.json",
        "weights/model.safetensors",
        "shards/huge.bin",
    }

    done = by_path["config.json"]
    assert done["status"] == "complete"
    assert done["expected_size_label"] == "1.000 KB"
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


def test_get_model_detail_stale_complete_outcome_does_not_mask_missing_or_invalid(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    """A prior success must not override live reconcile for gone or truncated files."""
    create_model(
        "org/stale-ok",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    model_dir = store.model_dir("org/stale-ok")
    (model_dir / "weights").mkdir(parents=True)
    (model_dir / "weights" / "model.safetensors").write_bytes(b"truncated")

    state = ModelDownloadState(repo_id="org/stale-ok", active=False)
    state.files["config.json"] = FileAttemptState(
        relative_path="config.json",
        expected_size=1000,
        transfer_path="http",
        progress_bytes=1000,
        outcome="complete",
    )
    state.files["weights/model.safetensors"] = FileAttemptState(
        relative_path="weights/model.safetensors",
        expected_size=2_500_000_000,
        transfer_path="http",
        progress_bytes=2_500_000_000,
        outcome="complete",
    )
    run_model_download_mod._download_states["org/stale-ok"] = state

    def inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        del repo_id, kwargs
        return [
            RepoFile(path="config.json", expected_size=1000),
            RepoFile(path="weights/model.safetensors", expected_size=2_500_000_000),
        ]

    detail = get_model_detail(
        "org/stale-ok",
        store=store,
        claims=claims,
        inventory=inventory,
    )
    by_path = {row["path"]: row for row in detail["files"]}
    assert by_path["config.json"]["status"] == "missing"
    assert by_path["weights/model.safetensors"]["status"] == "incomplete"


def test_get_model_detail_stale_failed_outcome_does_not_mask_complete(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    """A prior failure must not override live reconcile when the file is valid."""
    create_model(
        "org/stale-fail",
        store=store,
        claims=claims,
        run_download=lambda *a, **k: None,
        background=False,
    )
    model_dir = store.model_dir("org/stale-fail")
    (model_dir / "config.json").write_bytes(b"x" * 1000)
    _seed_file_outcome(
        "org/stale-fail",
        "config.json",
        expected_size=1000,
        outcome="failed",
        progress_bytes=100,
        retry_count=2,
        transfer_path="http",
    )

    def inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
        del repo_id, kwargs
        return [RepoFile(path="config.json", expected_size=1000)]

    detail = get_model_detail(
        "org/stale-fail",
        store=store,
        claims=claims,
        inventory=inventory,
        verify=lambda **kwargs: True,
    )
    row = detail["files"][0]
    assert row["path"] == "config.json"
    assert row["status"] == "complete"
    assert row["retry_count"] == 2
    assert row["transfer_path"] == "http"


def test_jinja_model_list_escapes_repo_names_and_exposes_status_targets(
    store: DownloadStore,
    claims: TransferClaims,
) -> None:
    nasty = 'org/<script>alert(1)</script>"onclick="'
    store.ensure_model(nasty)
    rows = list_models(store=store, claims=claims)
    html = _jinja_env().get_template("model_list.html").render(
        models=rows,
        request=_FakeRequest("/"),
    )

    assert 'id="create-model-button"' in html
    assert 'data-bs-target="#create-model-modal"' in html
    assert 'id="create-model-modal"' in html
    assert 'id="model-detail-modal"' in html
    assert 'id="create-model-form"' in html
    assert 'name="repo_id"' in html
    assert 'data-hf-open-model="' in html
    assert 'data-bs-theme="dark"' in html
    assert 'class="navbar' in html
    assert 'href="/settings"' in html
    assert 'data-hf-status-root' in html
    assert 'data-hf-status-url="/api/status"' in html
    assert "data-hf-size" in html
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert 'data-repo-id="' in html
    assert "Create" in html
    assert "Open" in html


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
            request=_FakeRequest(f"/models/{detail['repo_id']}"),
        )
    )

    assert 'class="navbar' in html
    assert 'href="/settings"' in html
    assert "update-model-form" not in html
    assert "delete-model-form" not in html
    assert 'name="action"' not in html
    assert 'id="hf-error-modal"' in html
    assert "data-hf-progress" in html
    assert "data-hf-size" in html
    assert "50.000 MB" in html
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
    monkeypatch.setattr(store, "local_usage", lambda repo_id: (2_000_000_000, 1))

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
        assert 'id="create-model-button"' in listing.text
        assert 'id="create-model-modal"' in listing.text
        assert "org/page" in listing.text
        assert "data-hf-download-folder" in listing.text
        assert f">{store.dest_dir}</code>" in listing.text
        assert "2.000 GB" in listing.text
        assert " downloading" not in listing.text
        assert "data-hf-size" in listing.text
        assert "/static/app.css" in listing.text
        assert 'class="update-model-form' in listing.text
        assert 'class="delete-model-form' in listing.text
        assert 'name="action" value="update"' in listing.text
        assert 'name="action" value="delete"' in listing.text
        assert 'name="confirmed" value="true"' in listing.text
        assert "confirm(" in listing.text
        assert 'data-hf-busy-label="Updating…"' in listing.text
        assert 'data-hf-busy-label="Deleting…"' in listing.text

        detail = client.get("/models/org/page")
        assert detail.status_code == 200
        assert "org/page" in detail.text
        assert "config.json" in detail.text
        assert "weights/model.safetensors" in detail.text
        assert "shards/huge.bin" in detail.text
        assert "Transfer path" in detail.text
        assert "large_file" in detail.text
        assert "http" in detail.text
        assert "update-model-form" not in detail.text
        assert "delete-model-form" not in detail.text
        assert 'id="hf-error-modal"' in detail.text
        assert "data-hf-progress" in detail.text
