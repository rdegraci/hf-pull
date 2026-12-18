"""SessionLog: per-run session-*.log under <appdir>/logs.

Report the session log path at daemon run start and exit. Keep session logs
separate from daemon.log. Skip session logging for --show-config.
"""

from __future__ import annotations

import logging
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from hf_pull.paths import get_app_dir

LOGGER_NAME = "hf_pull"
DAEMON_LOG_NAME = "daemon.log"
_SESSION_LOG_PATH: Path | None = None


def logs_dir(directory: Path | None = None) -> Path:
    path = (directory or get_app_dir()) / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def session_log_path(directory: Path | None = None) -> Path:
    """Return a new session-*.log path (never daemon.log)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short_id = uuid.uuid4().hex[:8]
    path = logs_dir(directory) / f"session-{stamp}-{short_id}.log"
    if path.name == DAEMON_LOG_NAME:
        raise RuntimeError("session log must not be daemon.log")
    return path


def is_session_log(path: Path) -> bool:
    """True when path is a session-*.log file, not daemon.log."""
    name = path.name
    return name.startswith("session-") and name.endswith(".log") and name != DAEMON_LOG_NAME


def get_session_log_path() -> Path | None:
    """Return the active session log path, if session logging is active."""
    return _SESSION_LOG_PATH


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def setup_session_logging(
    *,
    app_directory: Path | None = None,
    level: int = logging.DEBUG,
    console: bool = True,
) -> Path:
    """DEBUG+ to a new session file; optional INFO+ on stderr.

    Opt-in: call only from entrypoints that want a session log.
    Does not open or write daemon.log.
    """
    global _SESSION_LOG_PATH
    log_path = session_log_path(app_directory)
    if not is_session_log(log_path):
        raise RuntimeError(f"refusing non-session log path: {log_path}")
    logger = get_logger()
    logger.handlers.clear()
    logger.setLevel(level)
    logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    # Child loggers (hf_pull.application.*, hf_pull.infrastructure.*) propagate
    # here by default; keep them at DEBUG so the file handler sees everything.
    logger.debug("Session logging started: %s", log_path)
    _SESSION_LOG_PATH = log_path
    return log_path


STATUS_POLL_PATH = "/api/status"


class StatusPollAccessFilter(logging.Filter):
    """Drop Uvicorn access lines for the UI's status poll.

    The model list polls ``/api/status`` every 2 seconds; logging each one
    hides the download and Verify lines in ``daemon.log``.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            return not str(args[2]).startswith(STATUS_POLL_PATH)
        return True


def uvicorn_log_config() -> dict:
    """Uvicorn logging: timestamps on every line, status polls not logged."""
    import copy

    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config["formatters"]["default"]["fmt"] = "%(asctime)s %(levelprefix)s %(message)s"
    config["formatters"]["default"]["datefmt"] = "%Y-%m-%d %H:%M:%S"
    config["formatters"]["access"]["fmt"] = (
        '%(asctime)s %(levelprefix)s %(client_addr)s - "%(request_line)s" '
        "%(status_code)s"
    )
    config["formatters"]["access"]["datefmt"] = "%Y-%m-%d %H:%M:%S"
    config.setdefault("filters", {})["status_poll"] = {
        "()": "hf_pull.logging_setup.StatusPollAccessFilter"
    }
    config["handlers"]["access"]["filters"] = ["status_poll"]
    return config


def shutdown_logging() -> Path | None:
    """Flush and close all handlers on the package logger; clear session path."""
    global _SESSION_LOG_PATH
    logger = get_logger()
    for handler in list(logger.handlers):
        handler.flush()
        handler.close()
        logger.removeHandler(handler)
    path = _SESSION_LOG_PATH
    _SESSION_LOG_PATH = None
    return path


def print_session_log_path(log_path: Path | None) -> None:
    if log_path is not None:
        print(f"Log file: {log_path}", file=sys.stderr)


@contextmanager
def session_logging_scope(
    *,
    app_directory: Path | None = None,
    level: int = logging.DEBUG,
    console: bool = True,
) -> Iterator[Path]:
    """Daemon-run logging scope: create session-*.log, report path, then clean up.

    Prints ``Log file: …`` on entry and again on exit (including exception
    unwinding). Closes handlers and never treats daemon.log as the session file.
    """
    log_path = setup_session_logging(
        app_directory=app_directory,
        level=level,
        console=console,
    )
    try:
        print_session_log_path(log_path)
        yield log_path
    finally:
        path = shutdown_logging() or log_path
        print_session_log_path(path)
