"""LaunchAgent lifecycle: mocked launchctl and temporary paths only."""

from __future__ import annotations

import os
import plistlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hf_pull import daemon


def _ok_result(stdout: str = "", stderr: str = "") -> MagicMock:
    result = MagicMock()
    result.returncode = 0
    result.stdout = stdout
    result.stderr = stderr
    return result


def _fail_result(stderr: str = "failed", stdout: str = "") -> MagicMock:
    result = MagicMock()
    result.returncode = 1
    result.stdout = stdout
    result.stderr = stderr
    return result


@pytest.fixture
def darwin_agent(tmp_path, monkeypatch):
    """Isolate LaunchAgent writes under tmp_path; never touch real LaunchAgents."""
    monkeypatch.setattr(daemon.sys, "platform", "darwin")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "logs").mkdir()
    plist = tmp_path / "Library" / "LaunchAgents" / f"{daemon.LABEL}.plist"
    monkeypatch.setattr(daemon, "ensure_app_dir", lambda: app_dir)
    monkeypatch.setattr(daemon, "default_plist_path", lambda: plist)
    monkeypatch.setattr(daemon, "_uid", lambda: 501)
    calls: list[list[str]] = []

    def fake_launchctl(args: list[str]):
        calls.append(list(args))
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    return {
        "app_dir": app_dir,
        "plist": plist,
        "calls": calls,
        "uid": 501,
        "domain": "gui/501",
    }


def test_label_and_default_plist_path(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert daemon.default_label() == "com.hf-pull.daemon"
    assert daemon.LABEL == "com.hf-pull.daemon"
    assert daemon.default_plist_path() == (
        tmp_path / "Library" / "LaunchAgents" / "com.hf-pull.daemon.plist"
    )


def test_domain_uses_gui_uid(monkeypatch):
    monkeypatch.setattr(daemon, "_uid", lambda: 1234)
    assert daemon._domain() == "gui/1234"


def test_resolve_prefers_installed_hf_pull(monkeypatch):
    monkeypatch.setattr(daemon.shutil, "which", lambda name: "/opt/bin/hf-pull")
    assert daemon.resolve_daemon_command() == ["/opt/bin/hf-pull", "daemon", "run"]


def test_resolve_falls_back_to_python_module(monkeypatch):
    monkeypatch.setattr(daemon.shutil, "which", lambda name: None)
    monkeypatch.setattr(daemon.sys, "executable", "/usr/bin/python3.12")
    assert daemon.resolve_daemon_command() == [
        "/usr/bin/python3.12",
        "-m",
        "hf_pull",
        "daemon",
        "run",
    ]


def test_plist_bytes_has_required_keys(tmp_path):
    log_path = tmp_path / "logs" / "daemon.log"
    raw = daemon._plist_bytes(
        ["/usr/local/bin/hf-pull", "daemon", "run"],
        log_path,
    )
    parsed = plistlib.loads(raw)
    assert parsed["Label"] == "com.hf-pull.daemon"
    assert parsed["ProgramArguments"] == [
        "/usr/local/bin/hf-pull",
        "daemon",
        "run",
    ]
    assert parsed["RunAtLoad"] is True
    assert parsed["KeepAlive"] is True
    assert parsed["StandardOutPath"] == str(log_path)
    assert parsed["StandardErrorPath"] == str(log_path)


def test_install_writes_plist_and_bootstraps_gui_domain(darwin_agent, monkeypatch):
    ctx = darwin_agent
    monkeypatch.setattr(
        daemon,
        "resolve_daemon_command",
        lambda: ["/opt/bin/hf-pull", "daemon", "run"],
    )
    path = daemon.install()
    assert Path(path) == ctx["plist"]
    assert ctx["plist"].is_file()

    parsed = plistlib.loads(ctx["plist"].read_bytes())
    assert parsed["Label"] == "com.hf-pull.daemon"
    assert parsed["ProgramArguments"] == ["/opt/bin/hf-pull", "daemon", "run"]
    assert parsed["RunAtLoad"] is True
    assert parsed["KeepAlive"] is True
    log_path = str(ctx["app_dir"] / "logs" / "daemon.log")
    assert parsed["StandardOutPath"] == log_path
    assert parsed["StandardErrorPath"] == log_path

    assert ["bootout", f"{ctx['domain']}/{daemon.LABEL}"] in ctx["calls"]
    assert ["bootstrap", ctx["domain"], str(ctx["plist"])] in ctx["calls"]


def test_install_falls_back_to_load_when_bootstrap_fails(darwin_agent, monkeypatch):
    ctx = darwin_agent
    monkeypatch.setattr(
        daemon,
        "resolve_daemon_command",
        lambda: ["hf-pull", "daemon", "run"],
    )

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootstrap":
            return _fail_result("Bootstrap failed: Input/output error")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.install()
    assert ["load", "-w", str(ctx["plist"])] in ctx["calls"]


def test_uninstall_bootouts_and_removes_plist(darwin_agent):
    ctx = darwin_agent
    ctx["plist"].parent.mkdir(parents=True, exist_ok=True)
    ctx["plist"].write_bytes(b"placeholder")
    daemon.uninstall()
    assert ["bootout", f"{ctx['domain']}/{daemon.LABEL}"] in ctx["calls"]
    assert not ctx["plist"].exists()


def test_uninstall_falls_back_to_unload_then_removes_plist(darwin_agent, monkeypatch):
    ctx = darwin_agent
    ctx["plist"].parent.mkdir(parents=True, exist_ok=True)
    ctx["plist"].write_bytes(b"placeholder")
    target = f"{ctx['domain']}/{daemon.LABEL}"

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootout":
            return _fail_result("Boot-out failed: 5: Input/output error")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.uninstall()
    assert ["bootout", target] in ctx["calls"]
    assert ["unload", "-w", str(ctx["plist"])] in ctx["calls"]
    assert not ctx["plist"].exists()


def test_uninstall_removes_plist_when_job_confirmed_absent(darwin_agent, monkeypatch):
    ctx = darwin_agent
    ctx["plist"].parent.mkdir(parents=True, exist_ok=True)
    ctx["plist"].write_bytes(b"placeholder")
    target = f"{ctx['domain']}/{daemon.LABEL}"

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootout":
            return _fail_result("No such process")
        if args[0] == "unload":
            return _fail_result("Could not find specified service")
        if args[0] == "print":
            return _fail_result("Could not find service")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.uninstall()
    assert ["print", target] in ctx["calls"]
    assert not ctx["plist"].exists()


def test_uninstall_retains_plist_when_job_still_loaded(darwin_agent, monkeypatch):
    """Regression: bootout+unload fail while job remains loaded.

    Must not delete the plist; KeepAlive can keep the daemon running.
    """
    ctx = darwin_agent
    ctx["plist"].parent.mkdir(parents=True, exist_ok=True)
    ctx["plist"].write_bytes(b"placeholder")
    target = f"{ctx['domain']}/{daemon.LABEL}"

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootout":
            return _fail_result("Boot-out failed: 5: Input/output error")
        if args[0] == "unload":
            return _fail_result("Unload failed: 5: Input/output error")
        if args[0] == "print":
            return _ok_result(stdout="state = running\n")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    with pytest.raises(RuntimeError, match="Boot-out failed|launchctl uninstall failed"):
        daemon.uninstall()
    assert ["bootout", target] in ctx["calls"]
    assert ["unload", "-w", str(ctx["plist"])] in ctx["calls"]
    assert ["print", target] in ctx["calls"]
    assert ctx["plist"].exists()


def test_start_kickstarts_gui_target(darwin_agent):
    ctx = darwin_agent
    daemon.start()
    assert ctx["calls"][0] == ["kickstart", "-k", f"{ctx['domain']}/{daemon.LABEL}"]


def test_start_bootstraps_when_not_loaded(darwin_agent, monkeypatch):
    ctx = darwin_agent
    ctx["plist"].parent.mkdir(parents=True, exist_ok=True)
    ctx["plist"].write_bytes(
        daemon._plist_bytes(["hf-pull", "daemon", "run"], ctx["app_dir"] / "logs" / "daemon.log")
    )

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "kickstart" and len(ctx["calls"]) == 1:
            return _fail_result("Could not find service")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.start()
    assert ["bootstrap", ctx["domain"], str(ctx["plist"])] in ctx["calls"]
    assert any(c[0] == "kickstart" for c in ctx["calls"][1:])


def test_start_errors_when_not_installed(darwin_agent, monkeypatch):
    ctx = darwin_agent

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        return _fail_result("Could not find service")

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    with pytest.raises(RuntimeError, match="daemon not installed"):
        daemon.start()


def test_stop_uses_bootout(darwin_agent):
    ctx = darwin_agent
    daemon.stop()
    assert ctx["calls"][0] == ["bootout", f"{ctx['domain']}/{daemon.LABEL}"]


def test_stop_falls_back_to_unload(darwin_agent, monkeypatch):
    ctx = darwin_agent

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootout":
            return _fail_result("No such process")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.stop()
    assert ["unload", "-w", str(ctx["plist"])] in ctx["calls"]


def test_stop_fails_when_only_sigterm_would_succeed(darwin_agent, monkeypatch):
    """Regression: bootout+unload fail; SIGTERM alone must not count as stop.

    KeepAlive can relaunch a still-loaded job after a successful signal.
    """
    ctx = darwin_agent
    target = f"{ctx['domain']}/{daemon.LABEL}"

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootout":
            return _fail_result("Boot-out failed: 5: Input/output error")
        if args[0] == "unload":
            return _fail_result("Unload failed: 5: Input/output error")
        if args[0] == "kill":
            # Old buggy path treated this as success while the job stayed loaded.
            return _ok_result()
        if args[0] == "print":
            return _ok_result(stdout="state = running\n")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    with pytest.raises(RuntimeError, match="Boot-out failed|launchctl stop failed"):
        daemon.stop()
    assert ["bootout", target] in ctx["calls"]
    assert ["unload", "-w", str(ctx["plist"])] in ctx["calls"]
    assert ["kill", "SIGTERM", target] not in ctx["calls"]


def test_stop_succeeds_when_job_confirmed_absent(darwin_agent, monkeypatch):
    ctx = darwin_agent
    target = f"{ctx['domain']}/{daemon.LABEL}"

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "bootout":
            return _fail_result("No such process")
        if args[0] == "unload":
            return _fail_result("Could not find specified service")
        if args[0] == "print":
            return _fail_result("Could not find service")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.stop()
    assert ["print", target] in ctx["calls"]


def test_restart_kickstarts_without_stop_start(darwin_agent):
    ctx = darwin_agent
    daemon.restart()
    assert ctx["calls"] == [["kickstart", "-k", f"{ctx['domain']}/{daemon.LABEL}"]]


def test_restart_delegates_to_start_when_unloaded(darwin_agent, monkeypatch):
    ctx = darwin_agent
    ctx["plist"].parent.mkdir(parents=True, exist_ok=True)
    ctx["plist"].write_bytes(
        daemon._plist_bytes(
            ["hf-pull", "daemon", "run"],
            ctx["app_dir"] / "logs" / "daemon.log",
        )
    )
    bootstrapped = {"ok": False}

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "kickstart" and not bootstrapped["ok"]:
            return _fail_result("Could not find service")
        if args[0] in ("bootstrap", "load"):
            bootstrapped["ok"] = True
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.restart()
    assert any(c[0] == "bootstrap" or c[0] == "load" for c in ctx["calls"])


def test_status_prints_gui_target(darwin_agent, monkeypatch):
    ctx = darwin_agent

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        return _ok_result(stdout="state = running\n")

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    out = daemon.status()
    assert out == "state = running"
    assert ctx["calls"][0] == ["print", f"{ctx['domain']}/{daemon.LABEL}"]


def test_status_falls_back_to_list(darwin_agent, monkeypatch):
    ctx = darwin_agent

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        if args[0] == "print":
            return _fail_result("Could not find service")
        return _ok_result(stdout="PID\tStatus\tLabel\n123\t0\tcom.hf-pull.daemon\n")

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    out = daemon.status()
    assert "com.hf-pull.daemon" in out
    assert ["list", daemon.LABEL] in ctx["calls"]


def test_status_not_loaded(darwin_agent, monkeypatch):
    ctx = darwin_agent

    def fake_launchctl(args: list[str]):
        ctx["calls"].append(list(args))
        return _fail_result("Could not find service")

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    assert daemon.status() == f"{daemon.LABEL}: not loaded"


@pytest.mark.parametrize(
    "action",
    ["install", "uninstall", "start", "stop", "restart", "status"],
)
def test_launchd_ops_refuse_off_macos(action, monkeypatch):
    monkeypatch.setattr(daemon.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="require macOS"):
        getattr(daemon, action)()


def test_require_macos_mentions_foreground_run(monkeypatch):
    monkeypatch.setattr(daemon.sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="daemon run"):
        daemon.require_macos()


def test_run_server_available_without_macos_gate(monkeypatch, tmp_path):
    """Foreground run must not call require_macos (Linux-safe)."""
    import inspect

    assert "require_macos" not in inspect.getsource(daemon.run_server)

    def boom() -> None:
        raise AssertionError("require_macos must not run for daemon run")

    monkeypatch.setattr(daemon, "require_macos", boom)
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "logs").mkdir()
    monkeypatch.setattr(daemon, "ensure_app_dir", lambda: app_dir)
    monkeypatch.setattr(daemon, "_load_config", lambda: ("127.0.0.1", 3066))

    from contextlib import contextmanager

    session_log = app_dir / "logs" / "session-test.log"

    @contextmanager
    def fake_scope(*, app_directory=None, **_kwargs):
        yield session_log

    monkeypatch.setattr("hf_pull.logging_setup.session_logging_scope", fake_scope)
    monkeypatch.setattr("hf_pull.logging_setup.get_logger", lambda: MagicMock())
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: None)
    monkeypatch.setattr("hf_pull.server.create_app", lambda: MagicMock())

    assert daemon.run_server() == 0


def test_cli_daemon_sequence_install_status_stop(tmp_path, monkeypatch, capsys):
    """End-to-end CLI command sequence with mocked launchctl and temp paths."""
    monkeypatch.setattr(daemon.sys, "platform", "darwin")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "logs").mkdir()
    plist = tmp_path / "LaunchAgents" / "com.hf-pull.daemon.plist"
    monkeypatch.setattr("hf_pull.paths.get_app_dir", lambda: app_dir)
    monkeypatch.setattr(daemon, "ensure_app_dir", lambda: app_dir)
    monkeypatch.setattr(daemon, "default_plist_path", lambda: plist)
    monkeypatch.setattr(daemon, "_uid", lambda: os.getuid())
    monkeypatch.setattr(
        daemon,
        "resolve_daemon_command",
        lambda: ["hf-pull", "daemon", "run"],
    )
    calls: list[list[str]] = []

    def fake_launchctl(args: list[str]):
        calls.append(list(args))
        if args[0] == "print":
            return _ok_result(stdout="state = running")
        return _ok_result()

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    monkeypatch.setattr(daemon, "busy_models", lambda: [])

    from hf_pull.cli import main

    assert main(["daemon", "install"]) == 0
    assert plist.is_file()
    parsed = plistlib.loads(plist.read_bytes())
    assert parsed["Label"] == "com.hf-pull.daemon"
    assert parsed["RunAtLoad"] is True
    assert parsed["KeepAlive"] is True

    assert main(["daemon", "status"]) == 0
    assert main(["daemon", "stop"]) == 0
    out = capsys.readouterr().out
    assert "state = running" in out or "stopped" in out
    assert any(c[0] == "bootstrap" or c[0] == "load" for c in calls)
    assert any(c[0] == "bootout" for c in calls)
