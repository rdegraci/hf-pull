"""LaunchAgent: macOS com.hf-pull.daemon lifecycle helpers.

Extend these helpers for install/uninstall/start/stop/restart/status/run.
Prefer the installed hf-pull executable, falling back to python -m hf_pull;
configure RunAtLoad and KeepAlive; send agent output to <appdir>/logs/daemon.log.
Refuse unsupported launchd operations off macOS; keep launchctl and paths
mockable in tests.

Label: com.hf-pull.daemon
Plist: ~/Library/LaunchAgents/com.hf-pull.daemon.plist
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import yaml

from hf_pull.paths import ensure_app_dir

LABEL = "com.hf-pull.daemon"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3066


def require_macos() -> None:
    """Refuse launchd lifecycle ops off macOS; foreground ``daemon run`` stays available."""
    if sys.platform != "darwin":
        raise RuntimeError(
            "LaunchAgent commands (install, uninstall, start, stop, restart, "
            "status) require macOS. Use 'hf-pull daemon run' for foreground "
            "on Linux or other platforms."
        )


def default_label() -> str:
    return LABEL


def default_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _uid() -> int:
    return os.getuid()


def _domain() -> str:
    return f"gui/{_uid()}"


BUSY_ACTIVITIES = ("download", "queued", "verify")


def busy_models(*, timeout: float = 2.0) -> list[tuple[str, str]]:
    """Return ``(repo_id, activity)`` for models downloading, queued, or verifying.

    Asks the running server's ``/api/status``. Returns an empty list when the
    server is not reachable, since there is then nothing to interrupt.
    """
    host, port = _load_config()
    url_host = f"[{host}]" if ":" in host else host
    url = f"http://{url_host}:{port}/api/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            data = json.load(response)
    except (OSError, ValueError):
        return []
    models = data.get("models") if isinstance(data, dict) else None
    busy: list[tuple[str, str]] = []
    for model in models or []:
        if isinstance(model, dict) and model.get("activity") in BUSY_ACTIVITIES:
            busy.append((str(model.get("repo_id")), str(model.get("activity"))))
    return busy


def _load_config() -> tuple[str, int]:
    app_dir = ensure_app_dir()
    config_path = app_dir / "config.yaml"
    host = DEFAULT_HOST
    port = DEFAULT_PORT
    if config_path.is_file():
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict):
            if "host" in data and data["host"] is not None:
                host = str(data["host"])
            if "port" in data and data["port"] is not None:
                port = int(data["port"])
    return host, port


def resolve_daemon_command() -> list[str]:
    which = shutil.which("hf-pull")
    if which:
        return [which, "daemon", "run"]
    return [sys.executable, "-m", "hf_pull", "daemon", "run"]


def _plist_bytes(program_args: list[str], log_path: Path) -> bytes:
    payload = {
        "Label": LABEL,
        "ProgramArguments": [str(arg) for arg in program_args],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


def _launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["launchctl", *args],
        check=False,
        capture_output=True,
        text=True,
    )


def install() -> str:
    require_macos()
    app_dir = ensure_app_dir()
    log_path = app_dir / "logs" / "daemon.log"
    plist = default_plist_path()
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(_plist_bytes(resolve_daemon_command(), log_path))
    _launchctl(["bootout", f"{_domain()}/{LABEL}"])
    result = _launchctl(["bootstrap", _domain(), str(plist)])
    if result.returncode != 0 and "already bootstrapped" not in (result.stderr or ""):
        result = _launchctl(["load", "-w", str(plist)])
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "launchctl load failed")
    return str(plist)


def uninstall() -> None:
    """Remove the LaunchAgent job, then delete the saved plist.

    Only unlink the plist after bootout/unload succeeds or the GUI job is
    confirmed absent. If removal fails and the job is still loaded, report
    the launchctl error and retain the plist so KeepAlive cannot outlive
    the install record.
    """
    require_macos()
    plist = default_plist_path()
    target = f"{_domain()}/{LABEL}"
    result = _launchctl(["bootout", target])
    if result.returncode != 0:
        unloaded = _launchctl(["unload", "-w", str(plist)])
        if unloaded.returncode != 0 and _job_is_loaded(target):
            raise RuntimeError(
                (result.stderr or unloaded.stderr or "").strip()
                or "launchctl uninstall failed"
            )
    if plist.exists():
        plist.unlink()


def start() -> None:
    require_macos()
    target = f"{_domain()}/{LABEL}"
    result = _launchctl(["kickstart", "-k", target])
    if result.returncode == 0:
        return
    # Job may be unloaded after stop/bootout — bring the plist back.
    plist = default_plist_path()
    if not plist.is_file():
        raise RuntimeError("daemon not installed; run: hf-pull daemon install")
    boot = _launchctl(["bootstrap", _domain(), str(plist)])
    if boot.returncode != 0 and "already bootstrapped" not in (boot.stderr or ""):
        loaded = _launchctl(["load", "-w", str(plist)])
        if loaded.returncode != 0:
            raise RuntimeError(
                (boot.stderr or loaded.stderr or "").strip()
                or "launchctl start failed"
            )
    kicked = _launchctl(["kickstart", "-k", target])
    if kicked.returncode != 0:
        legacy = _launchctl(["start", LABEL])
        if legacy.returncode != 0:
            raise RuntimeError(
                (kicked.stderr or legacy.stderr or "").strip()
                or "launchctl start failed"
            )


def _job_is_loaded(target: str) -> bool:
    """True when launchctl can print the gui-domain job (still loaded)."""
    printed = _launchctl(["print", target])
    return printed.returncode == 0


def stop() -> None:
    """Unload the LaunchAgent so KeepAlive cannot immediately respawn it.

    Success means bootout/unload worked, or the job is confirmed absent.
    Signaling alone is not enough: KeepAlive can relaunch a still-loaded job.
    """
    require_macos()
    target = f"{_domain()}/{LABEL}"
    result = _launchctl(["bootout", target])
    if result.returncode == 0:
        return
    plist = default_plist_path()
    unloaded = _launchctl(["unload", "-w", str(plist)])
    if unloaded.returncode == 0:
        return
    # Both unload attempts failed. SIGTERM would not unload the job; KeepAlive
    # can respawn it. Only succeed if the job is already gone.
    if not _job_is_loaded(target):
        return
    raise RuntimeError(
        (result.stderr or unloaded.stderr or "").strip()
        or "launchctl stop failed"
    )


def restart() -> None:
    """Hard-restart the running job in one step.

    Do not stop()+start(): the plist uses KeepAlive, so stop only schedules a
    respawn and the following kickstart races launchd's throttle window.
    """
    require_macos()
    target = f"{_domain()}/{LABEL}"
    result = _launchctl(["kickstart", "-k", target])
    if result.returncode == 0:
        return
    # Not loaded (for example after a real stop) — start loads then kicks.
    start()


def status() -> str:
    require_macos()
    result = _launchctl(["print", f"{_domain()}/{LABEL}"])
    if result.returncode == 0:
        return result.stdout.strip()
    result = _launchctl(["list", LABEL])
    if result.returncode == 0:
        return result.stdout.strip()
    return f"{LABEL}: not loaded"


def run_server() -> int:
    """Foreground Uvicorn process for daemon run / LaunchAgent."""
    import uvicorn

    from hf_pull.logging_setup import (
        get_logger,
        session_logging_scope,
        uvicorn_log_config,
    )
    from hf_pull.server import create_app

    app_dir = ensure_app_dir()
    exit_code = 0
    with session_logging_scope(app_directory=app_dir) as log_path:
        host, port = _load_config()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise RuntimeError(
                f"Refusing to bind non-loopback host {host!r}; "
                "set host to 127.0.0.1 in config.yaml"
            )
        log = get_logger()
        log.info(
            "Daemon starting hf-pull host=%s port=%s app_dir=%s session_log=%s",
            host,
            port,
            app_dir,
            log_path,
        )
        try:
            uvicorn.run(
                create_app(),
                host=host,
                port=port,
                log_level="info",
                log_config=uvicorn_log_config(),
            )
            log.info("Daemon uvicorn exited cleanly")
        except Exception:
            exit_code = 1
            log.exception("Daemon server failed")
            raise
    return exit_code
