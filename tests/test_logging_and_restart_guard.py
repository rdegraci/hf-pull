"""Readable logs (progress lines, timestamps, no poll noise) and restart guard."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from hf_pull import cli, daemon
from hf_pull.application import progress_format
from hf_pull.application.progress_format import ProgressLogTimer, progress_fields
from hf_pull.application.run_model_download import (
    reset_download_states,
    run_model_download,
)
from hf_pull.domain.file_status import FileStatus
from hf_pull.domain.repo_file import RepoFile
from hf_pull.domain.work_item import WorkItem
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.logging_setup import (
    StatusPollAccessFilter,
    get_logger,
    setup_session_logging,
    shutdown_logging,
    uvicorn_log_config,
)


def _access_record(path: str) -> logging.LogRecord:
    return logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", path, "1.1", 200),
        None,
    )


# ---- daemon.log content -------------------------------------------------------


def test_status_poll_access_lines_are_dropped() -> None:
    f = StatusPollAccessFilter()
    assert f.filter(_access_record("/api/status")) is False
    assert f.filter(_access_record("/api/status?repo_id=org/m")) is False
    assert f.filter(_access_record("/")) is True
    assert f.filter(_access_record("/models/org/m")) is True


def test_uvicorn_log_config_adds_timestamps_and_filter() -> None:
    config = uvicorn_log_config()
    assert config["formatters"]["default"]["fmt"].startswith("%(asctime)s")
    assert config["formatters"]["access"]["fmt"].startswith("%(asctime)s")
    assert config["handlers"]["access"]["filters"] == ["status_poll"]
    assert config["filters"]["status_poll"]["()"].endswith("StatusPollAccessFilter")


def test_console_lines_have_timestamps(tmp_path: Path) -> None:
    propagate = get_logger().propagate
    setup_session_logging(app_directory=tmp_path, console=True)
    try:
        streams = [
            h
            for h in get_logger().handlers
            if type(h) is logging.StreamHandler
        ]
        assert streams
        assert "%(asctime)s" in streams[0].formatter._fmt  # type: ignore[union-attr]
    finally:
        shutdown_logging()
        get_logger().propagate = propagate


# ---- periodic progress lines --------------------------------------------------


def test_progress_timer_reports_rate_once_per_interval() -> None:
    clock = [0.0]
    timer = ProgressLogTimer(
        start_bytes=0, interval_seconds=60, monotonic=lambda: clock[0]
    )
    clock[0] = 30
    assert timer.due(10_000_000) is None
    clock[0] = 60
    assert timer.due(60_000_000) == pytest.approx(1_000_000)
    clock[0] = 90
    assert timer.due(90_000_000) is None
    clock[0] = 120
    assert timer.due(180_000_000) == pytest.approx(2_000_000)
    assert progress_fields(6_298_000_000, 510_311_062_017, 19_000_000) == (
        "percent=1.234 done=6.298 GB / 510.311 GB rate=19.0 MB/s"
    )


def test_download_writes_progress_lines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(progress_format, "PROGRESS_LOG_SECONDS", 0.0)
    reset_download_states()
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/live")

    def transfer(*, destination: Path, expected_size: int, on_progress: Any = None, **kw: Any) -> None:
        for nbytes in (4, expected_size):
            on_progress(nbytes)
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"x" * expected_size)

    item = WorkItem(
        file=RepoFile(path="a.bin", expected_size=10, digest=None, revision="a" * 40),
        status=FileStatus.MISSING,
        local_size=0,
    )
    get_logger().addHandler(caplog.handler)
    try:
        caplog.set_level(logging.INFO, logger="hf_pull")
        run_model_download(
            "org/live",
            store=store,
            queue=[item],
            max_retries=0,
            select_path=lambda size, **kw: "http",
            transfer=transfer,
            verify=lambda *, path, expected_size, **kw: True,
            sleep=lambda _s: None,
        )
    finally:
        get_logger().removeHandler(caplog.handler)
        reset_download_states()
    lines = [r.getMessage() for r in caplog.records if "download progress" in r.getMessage()]
    assert any("file=a.bin" in line and "percent=40.000" in line for line in lines)
    assert any("percent=100.000" in line for line in lines)


# ---- restart guard ------------------------------------------------------------


def test_busy_models_reads_status_and_ignores_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "models": [
            {"repo_id": "a/x", "activity": "verify"},
            {"repo_id": "b/y", "activity": "idle"},
            {"repo_id": "c/z", "activity": "queued"},
            {"repo_id": "d/w", "activity": "download"},
        ]
    }
    monkeypatch.setattr(daemon, "_load_config", lambda: ("127.0.0.1", 3066))
    seen: list[str] = []

    def fake_urlopen(url: str, timeout: float) -> Any:
        seen.append(url)
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr(daemon.urllib.request, "urlopen", fake_urlopen)
    assert daemon.busy_models() == [
        ("a/x", "verify"),
        ("c/z", "queued"),
        ("d/w", "download"),
    ]
    assert seen == ["http://127.0.0.1:3066/api/status"]


def test_busy_models_is_empty_when_server_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daemon, "_load_config", lambda: ("127.0.0.1", 3066))

    def refuse(url: str, timeout: float) -> Any:
        raise ConnectionRefusedError("down")

    monkeypatch.setattr(daemon.urllib.request, "urlopen", refuse)
    assert daemon.busy_models() == []


@pytest.mark.parametrize("action", ["restart", "stop"])
def test_restart_and_stop_refuse_while_busy_unless_forced(
    action: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(daemon, "busy_models", lambda: [("org/m", "verify")])
    calls: list[str] = []
    monkeypatch.setattr(daemon, action, lambda: calls.append(action))

    assert cli._run_daemon_command(cli._parse_args(["daemon", action])) == 1
    assert calls == []
    err = capsys.readouterr().err
    assert "org/m: verify" in err and "--force" in err

    assert cli._run_daemon_command(cli._parse_args(["daemon", action, "--force"])) == 0
    assert calls == [action]


def test_restart_proceeds_when_nothing_is_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(daemon, "busy_models", lambda: [])
    calls: list[str] = []
    monkeypatch.setattr(daemon, "restart", lambda: calls.append("restart"))
    assert cli._run_daemon_command(cli._parse_args(["daemon", "restart"])) == 0
    assert calls == ["restart"]
