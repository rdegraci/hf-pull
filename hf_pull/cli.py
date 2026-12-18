"""DaemonCli: thin argparse entry for hf-pull and python -m hf_pull.

Retains --help, --version, and --show-config. Delegates daemon
install|uninstall|start|stop|restart|status|run to hf_pull.daemon.
"""

from __future__ import annotations

import argparse
import sys

from hf_pull import __version__, daemon
from hf_pull.logging_setup import (
    get_logger,
    print_session_log_path,
    setup_session_logging,
    shutdown_logging,
)
from hf_pull.paths import ensure_app_dir


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="hf-pull",
        description=(
            "focused localhost tool whose sole purpose is "
            "reliable acquisition of large files"
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--show-config",
        action="store_true",
        help="Print the user app directory and exit.",
    )
    sub = parser.add_subparsers(dest="command")

    daemon_p = sub.add_parser("daemon", help="LaunchAgent / server lifecycle")
    daemon_sub = daemon_p.add_subparsers(dest="daemon_command", required=True)
    for name in (
        "install",
        "uninstall",
        "start",
        "stop",
        "restart",
        "status",
        "run",
    ):
        daemon_sub.add_parser(name)

    return parser.parse_args(argv)


def _run_daemon_command(args: argparse.Namespace) -> int:
    action = args.daemon_command
    if action == "run":
        return daemon.run_server()
    if action == "install":
        path = daemon.install()
        print(path)
        return 0
    if action == "uninstall":
        daemon.uninstall()
        print("uninstalled")
        return 0
    if action == "start":
        daemon.start()
        print("started")
        return 0
    if action == "stop":
        daemon.stop()
        print("stopped")
        return 0
    if action == "restart":
        daemon.restart()
        print("restarted")
        return 0
    if action == "status":
        print(daemon.status())
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    app_dir = ensure_app_dir()
    # --help / --version exit inside argparse before main continues.
    # --show-config skips session logging (quick path lookup only).
    if args.show_config:
        print(app_dir)
        return 0

    # daemon run manages its own session logging inside run_server().
    if args.command == "daemon" and args.daemon_command == "run":
        try:
            return _run_daemon_command(args)
        except Exception as exc:  # noqa: BLE001 — top-level CLI boundary
            print(f"error: {exc}", file=sys.stderr)
            return 1

    log_path = setup_session_logging(app_directory=app_dir)
    print_session_log_path(log_path)
    log = get_logger()
    exit_code = 0
    try:
        if args.command == "daemon":
            exit_code = _run_daemon_command(args)
        else:
            log.info("hf-pull %s starting", __version__)
            log.info("Session finished successfully")
    except Exception as exc:  # noqa: BLE001 — top-level CLI boundary
        log.exception("Session failed: %s", exc)
        print(f"error: {exc}", file=sys.stderr)
        exit_code = 1
    finally:
        path = shutdown_logging() or log_path
        print_session_log_path(path)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
