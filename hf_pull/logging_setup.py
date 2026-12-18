"""SessionLog: per-run session-*.log under <appdir>/logs.

Report the session log path at daemon run start and exit. Keep session logs
separate from daemon.log. Skip session logging for --show-config.
"""

from __future__ import annotations

import logging
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from hf_pull.paths import get_app_dir

LOGGER_NAME = "hf_pull"
_SESSION_LOG_PATH: Path | None = None


def logs_dir(directory: Path | None = None) -> Path:
    path = (directory or get_app_dir()) / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def session_log_path(directory: Path | None = None) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    short_id = uuid.uuid4().hex[:8]
    return logs_dir(directory) / f"session-{stamp}-{short_id}.log"


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def setup_session_logging(
    *,
    app_directory: Path | None = None,
    level: int = logging.DEBUG,
    console: bool = True,
) -> Path:
    """DEBUG+ to a new session file; optional INFO+ on stderr."""
    global _SESSION_LOG_PATH
    log_path = session_log_path(app_directory)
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
        console_handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(console_handler)

    _SESSION_LOG_PATH = log_path
    logger.debug("Session logging started: %s", log_path)
    return log_path


def shutdown_logging() -> Path | None:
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
