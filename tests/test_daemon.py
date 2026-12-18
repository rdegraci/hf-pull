import plistlib
from pathlib import Path
from unittest.mock import MagicMock

from hf_pull import daemon


def test_require_macos(monkeypatch):
    monkeypatch.setattr(daemon.sys, "platform", "linux")
    try:
        daemon.require_macos()
        raised = False
    except RuntimeError as exc:
        raised = True
        assert "macOS" in str(exc)
        assert "daemon run" in str(exc)
    assert raised


def test_install_writes_plist(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon.sys, "platform", "darwin")
    monkeypatch.setattr(daemon, "ensure_app_dir", lambda: tmp_path)
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    plist = tmp_path / "LaunchAgents" / "com.hf-pull.daemon.plist"
    monkeypatch.setattr(daemon, "default_plist_path", lambda: plist)
    monkeypatch.setattr(
        daemon,
        "resolve_daemon_command",
        lambda: ["hf-pull", "daemon", "run"],
    )

    calls = []

    def fake_launchctl(args):
        calls.append(args)
        result = MagicMock()
        result.returncode = 0
        result.stderr = ""
        result.stdout = ""
        return result

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    path = daemon.install()
    assert Path(path) == plist
    assert plist.is_file()
    body = plist.read_text(encoding="utf-8")
    assert "com.hf-pull.daemon" in body
    assert "daemon" in body
    assert any(call[0] == "bootstrap" or call[0] == "load" for call in calls)


def test_plist_escapes_special_characters(tmp_path):
    log_path = tmp_path / "logs" / "a&b<c>.log"
    raw = daemon._plist_bytes(
        ["/opt/bin/hf-pull & co", "daemon", "run"],
        log_path,
    )
    parsed = plistlib.loads(raw)
    assert parsed["Label"] == "com.hf-pull.daemon"
    assert parsed["ProgramArguments"][0] == "/opt/bin/hf-pull & co"
    assert parsed["StandardOutPath"] == str(log_path)
    text = raw.decode("utf-8")
    assert "&amp;" in text
    assert "&lt;" in text


def test_stop_uses_bootout(monkeypatch):
    monkeypatch.setattr(daemon.sys, "platform", "darwin")
    calls = []

    def fake_launchctl(args):
        calls.append(args)
        result = MagicMock()
        result.returncode = 0
        result.stderr = ""
        result.stdout = ""
        return result

    monkeypatch.setattr(daemon, "_launchctl", fake_launchctl)
    daemon.stop()
    assert calls[0][0] == "bootout"
