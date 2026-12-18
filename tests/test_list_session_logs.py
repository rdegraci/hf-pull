"""list_session_logs: safe listing and tailing of app-dir log files."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hf_pull.application.list_session_logs import (
    DEFAULT_TAIL_LINES,
    default_log_name,
    list_log_files,
    read_log_tail,
)
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.paths import ensure_app_dir
from hf_pull.server import create_app


@pytest.fixture
def app_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "app"
    monkeypatch.setattr("hf_pull.paths.get_app_dir", lambda: root)
    ensure_app_dir()
    return root


def test_list_and_tail_newest_first(app_dir: Path) -> None:
    logs = app_dir / "logs"
    (logs / "daemon.log").write_text("daemon line\n", encoding="utf-8")
    older = logs / "session-older.log"
    newer = logs / "session-newer.log"
    older.write_text("old\n", encoding="utf-8")
    newer.write_text("one\ntwo\nthree\n", encoding="utf-8")
    # Ensure newer mtime wins.
    older.touch()
    newer.write_text("one\ntwo\nthree\n", encoding="utf-8")

    files = list_log_files(app_dir=app_dir)
    names = [item.name for item in files]
    assert "session-newer.log" in names
    assert "daemon.log" in names
    assert default_log_name(app_dir=app_dir) == "session-newer.log"

    tail = read_log_tail("session-newer.log", app_dir=app_dir, lines=2)
    assert tail.exists is True
    assert tail.truncated is True
    assert tail.lines == ["two", "three"]
    assert tail.line_count == 2


def test_rejects_path_traversal(app_dir: Path) -> None:
    (app_dir / "secret.txt").write_text("nope\n", encoding="utf-8")
    tail = read_log_tail("../secret.txt", app_dir=app_dir)
    assert tail.exists is False
    assert tail.lines == []


def test_logs_page_lists_and_tails(app_dir: Path, tmp_path: Path) -> None:
    logs = app_dir / "logs"
    (logs / "daemon.log").write_text("daemon line 1\ndaemon line 2\n", encoding="utf-8")
    session = logs / "session-live.log"
    session.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")

    client = TestClient(
        create_app(
            store=DownloadStore(tmp_path / "downloads"),
            claims=TransferClaims(),
            run_download=lambda *a, **k: None,
            inventory=lambda *a, **k: [],
            background=False,
        )
    )
    with client:
        empty_home = client.get("/")
        assert empty_home.status_code == 200
        assert 'href="/logs"' in empty_home.text

        page = client.get("/logs")
        assert page.status_code == 200
        assert "session-live.log" in page.text
        assert 'id="logs-content"' in page.text
        assert 'id="logs-selected-name"' in page.text
        assert "gamma" in page.text

        selected = client.get("/logs?file=session-live.log&lines=2")
        assert selected.status_code == 200
        assert "session-live.log" in selected.text
        assert "beta" in selected.text
        assert "gamma" in selected.text
        assert "alpha" not in selected.text
        assert str(DEFAULT_TAIL_LINES) not in selected.text or "2" in selected.text

        rejected = client.get("/logs?file=../config.yaml")
        assert rejected.status_code == 200
        assert 'id="logs-missing"' in rejected.text
        assert "nope" not in rejected.text
