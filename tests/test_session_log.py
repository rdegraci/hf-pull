"""SessionLog: foreground daemon session-*.log create, report, cleanup."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from hf_pull import logging_setup
from hf_pull.logging_setup import (
    DAEMON_LOG_NAME,
    get_logger,
    get_session_log_path,
    is_session_log,
    print_session_log_path,
    session_log_path,
    session_logging_scope,
    setup_session_logging,
    shutdown_logging,
)


@pytest.fixture(autouse=True)
def _reset_session_logging() -> None:
    """Keep package logger clean between tests."""
    shutdown_logging()
    yield
    shutdown_logging()


def test_session_log_path_under_appdir_logs(tmp_path: Path) -> None:
    path = session_log_path(tmp_path)
    assert path.parent == tmp_path / "logs"
    assert path.name.startswith("session-")
    assert path.name.endswith(".log")
    assert path.name != DAEMON_LOG_NAME
    assert is_session_log(path)
    assert not is_session_log(tmp_path / "logs" / DAEMON_LOG_NAME)


def test_setup_writes_debug_and_is_not_daemon_log(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    log_path = setup_session_logging(app_directory=tmp_path, console=False)
    assert log_path.is_file()
    assert is_session_log(log_path)
    assert get_session_log_path() == log_path

    get_logger().debug("debug line for file")
    get_logger().info("info line for file")
    for handler in list(get_logger().handlers):
        handler.flush()

    body = log_path.read_text(encoding="utf-8")
    assert "debug line for file" in body
    assert "info line for file" in body
    assert DAEMON_LOG_NAME not in str(log_path)

    daemon_path = tmp_path / "logs" / DAEMON_LOG_NAME
    assert not daemon_path.exists()

    closed = shutdown_logging()
    assert closed == log_path
    assert get_session_log_path() is None
    assert not any(isinstance(h, logging.FileHandler) for h in get_logger().handlers)
    assert capsys.readouterr().err == ""


def test_session_logging_scope_prints_same_path_on_entry_and_exit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with session_logging_scope(app_directory=tmp_path, console=False) as log_path:
        assert log_path.is_file()
        assert is_session_log(log_path)
        get_logger().info("inside scope")
        for handler in list(get_logger().handlers):
            handler.flush()
        assert "inside scope" in log_path.read_text(encoding="utf-8")

    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.startswith("Log file:")]
    assert len(lines) == 2
    assert lines[0] == lines[1]
    assert lines[0] == f"Log file: {log_path}"
    assert get_session_log_path() is None
    assert not any(isinstance(h, logging.FileHandler) for h in get_logger().handlers)


def test_session_logging_scope_prints_path_on_exception_unwinding(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        with session_logging_scope(app_directory=tmp_path, console=False) as log_path:
            get_logger().error("before boom")
            for handler in list(get_logger().handlers):
                handler.flush()
            raise RuntimeError("boom")

    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.startswith("Log file:")]
    assert len(lines) == 2
    assert lines[0] == lines[1] == f"Log file: {log_path}"
    assert "before boom" in log_path.read_text(encoding="utf-8")
    assert get_session_log_path() is None
    assert not any(isinstance(h, logging.FileHandler) for h in get_logger().handlers)


def test_session_logging_scope_cleans_up_when_entry_announcement_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Entry Log file print must not skip shutdown_logging on write failure."""
    real_print = logging_setup.print_session_log_path
    call_count = 0

    def fail_first_announcement(log_path: Path | None) -> None:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise OSError("stderr closed")
        real_print(log_path)

    monkeypatch.setattr(logging_setup, "print_session_log_path", fail_first_announcement)

    with pytest.raises(OSError, match="stderr closed"):
        with session_logging_scope(app_directory=tmp_path, console=False):
            pytest.fail("must not enter body when entry announcement fails")

    assert call_count >= 1
    assert get_session_log_path() is None
    assert get_logger().handlers == []


def test_print_session_log_path_skips_none(
    capsys: pytest.CaptureFixture[str],
) -> None:
    print_session_log_path(None)
    assert capsys.readouterr().err == ""


def test_daemon_run_uses_session_scope_not_daemon_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Foreground daemon run must open session-*.log and report it twice."""
    from hf_pull import daemon

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "logs").mkdir()
    monkeypatch.setattr(daemon, "ensure_app_dir", lambda: app_dir)
    monkeypatch.setattr(daemon, "_load_config", lambda: ("127.0.0.1", 3066))
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    monkeypatch.setattr("hf_pull.server.create_app", lambda: object())

    assert daemon.run_server() == 0

    sessions = list((app_dir / "logs").glob("session-*.log"))
    assert len(sessions) == 1
    assert sessions[0].name != DAEMON_LOG_NAME
    body = sessions[0].read_text(encoding="utf-8")
    assert "Daemon starting hf-pull" in body
    assert "session_log=" in body

    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.startswith("Log file:")]
    assert len(lines) == 2
    assert lines[0] == lines[1]
    assert str(sessions[0]) in lines[0]
    assert not any(isinstance(h, logging.FileHandler) for h in get_logger().handlers)
    assert get_session_log_path() is None


def test_daemon_run_reports_log_on_early_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Non-loopback refusal still prints Log file on exit and closes handlers."""
    from hf_pull import daemon

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "logs").mkdir()
    monkeypatch.setattr(daemon, "ensure_app_dir", lambda: app_dir)
    monkeypatch.setattr(daemon, "_load_config", lambda: ("0.0.0.0", 3066))

    with pytest.raises(RuntimeError, match="non-loopback"):
        daemon.run_server()

    sessions = list((app_dir / "logs").glob("session-*.log"))
    assert len(sessions) == 1
    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.startswith("Log file:")]
    assert len(lines) == 2
    assert lines[0] == lines[1]
    assert not any(isinstance(h, logging.FileHandler) for h in get_logger().handlers)


def test_logging_is_opt_in_until_setup(tmp_path: Path) -> None:
    assert get_session_log_path() is None
    # Creating a path does not activate session logging or create the file.
    path = session_log_path(tmp_path)
    assert not path.exists()
    assert get_session_log_path() is None
    # No session FileHandler until setup_session_logging / scope.
    file_handlers = [
        h
        for h in logging.getLogger(logging_setup.LOGGER_NAME).handlers
        if isinstance(h, logging.FileHandler)
    ]
    assert file_handlers == []
