"""HttpTransfer: isolated Xet-disabled Hub worker without live Hub access."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from hf_pull.infrastructure import http_transfer
from hf_pull.infrastructure.http_transfer import (
    ENV_DISABLE_XET,
    HttpTransfer,
    HttpTransferError,
    HttpTransferHandle,
    download_one_file,
    incomplete_artifact_prefix,
    local_dir_for,
    require_immutable_commit,
    resolve_staged_artifact,
    worker_main,
)

# Full SHA-1 used across adapter/worker tests (inventory-style pin).
PINNED_COMMIT = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def test_local_dir_for_aligns_nested_paths(tmp_path: Path) -> None:
    dest = tmp_path / "weights" / "a.bin"
    assert local_dir_for(dest, "weights/a.bin") == tmp_path


def test_local_dir_for_accepts_orchestrator_part_staging(tmp_path: Path) -> None:
    """run_model_download passes ``<remote>.part`` as the transfer destination."""
    staged = tmp_path / "pytorch_model.bin.part"
    assert local_dir_for(staged, "pytorch_model.bin") == tmp_path
    nested = tmp_path / "weights" / "a.bin.part"
    assert local_dir_for(nested, "weights/a.bin") == tmp_path


def test_local_dir_for_rejects_misaligned_destination(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not end with remote_path"):
        local_dir_for(tmp_path / "a.bin", "weights/a.bin")
    with pytest.raises(ValueError, match="does not end with remote_path"):
        local_dir_for(tmp_path / "a.bin.part", "weights/a.bin")


def test_resolve_staged_artifact_prefers_growing_incomplete(tmp_path: Path) -> None:
    remote = "weights/a.bin"
    dest = tmp_path / remote
    cache = tmp_path / ".cache" / "huggingface" / "download" / "weights"
    cache.mkdir(parents=True)
    prefix = incomplete_artifact_prefix(remote)
    incomplete = cache / f"{prefix}.etag.incomplete"
    incomplete.write_bytes(b"partial")
    assert (
        resolve_staged_artifact(
            local_dir=tmp_path, remote_path=remote, destination=dest
        )
        == incomplete
    )


def test_resolve_staged_artifact_ignores_newer_unrelated_incomplete(
    tmp_path: Path,
) -> None:
    """A newer sibling leftover must not be attributed to this transfer."""
    remote = "weights/a.bin"
    dest = tmp_path / remote
    cache = tmp_path / ".cache" / "huggingface" / "download" / "weights"
    cache.mkdir(parents=True)

    ours = cache / f"{incomplete_artifact_prefix(remote)}.etag.incomplete"
    ours.write_bytes(b"ours")
    older_mtime = time.time() - 60
    os.utime(ours, (older_mtime, older_mtime))

    other_remote = "weights/b.bin"
    unrelated = cache / f"{incomplete_artifact_prefix(other_remote)}.etag.incomplete"
    unrelated.write_bytes(b"sibling-leftover")
    newer_mtime = time.time()
    os.utime(unrelated, (newer_mtime, newer_mtime))

    assert unrelated.stat().st_mtime_ns > ours.stat().st_mtime_ns
    assert (
        resolve_staged_artifact(
            local_dir=tmp_path, remote_path=remote, destination=dest
        )
        == ours
    )


def test_resolve_staged_artifact_falls_back_to_destination(tmp_path: Path) -> None:
    dest = tmp_path / "a.bin"
    assert (
        resolve_staged_artifact(
            local_dir=tmp_path, remote_path="a.bin", destination=dest
        )
        == dest
    )


def test_require_immutable_commit_accepts_full_sha() -> None:
    mixed = "AbCdEf0123456789AbCdEf0123456789AbCdEf01"
    assert require_immutable_commit(mixed) == mixed.lower()


@pytest.mark.parametrize(
    "revision",
    [
        None,
        "",
        "   ",
        "main",
        "master",
        "refs/heads/main",
        "v1.0.0",
        "deadbeef",  # abbreviated / not 40 hex
        "g" + ("a" * 39),  # non-hex
        "a" * 39,
        "a" * 41,
    ],
)
def test_require_immutable_commit_rejects_omitted_or_mutable(
    revision: str | None,
) -> None:
    with pytest.raises(ValueError, match="immutable commit"):
        require_immutable_commit(revision)


def test_worker_refuses_when_xet_not_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_DISABLE_XET, raising=False)
    code = worker_main(
        [
            "--repo-id",
            "org/model",
            "--remote-path",
            "a.bin",
            "--destination",
            "/tmp/a.bin",
            "--revision",
            PINNED_COMMIT,
        ]
    )
    assert code == 2


def test_worker_rejects_mutable_revision_before_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Branch names must fail before any Hub client import/download."""
    monkeypatch.setenv(ENV_DISABLE_XET, "1")
    imported: list[str] = []

    class _BoomHub:
        def __getattr__(self, name: str) -> Any:
            imported.append(name)
            raise AssertionError(f"Hub client must not be used for mutable revision ({name})")

    monkeypatch.setitem(sys.modules, "huggingface_hub", _BoomHub())
    code = worker_main(
        [
            "--repo-id",
            "org/model",
            "--remote-path",
            "a.bin",
            "--destination",
            "/tmp/a.bin",
            "--revision",
            "main",
        ]
    )
    assert code == 1
    assert imported == []


def test_worker_requires_revision_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV_DISABLE_XET, "1")
    with pytest.raises(SystemExit) as excinfo:
        worker_main(
            [
                "--repo-id",
                "org/model",
                "--remote-path",
                "a.bin",
                "--destination",
                "/tmp/a.bin",
            ]
        )
    assert excinfo.value.code == 2


def test_download_one_file_requires_xet_disabled_before_hub_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_DISABLE_XET, raising=False)
    with pytest.raises(RuntimeError, match=ENV_DISABLE_XET):
        download_one_file(
            repo_id="org/model",
            remote_path="a.bin",
            destination=tmp_path / "a.bin",
            revision=PINNED_COMMIT,
        )


def test_download_one_file_rejects_mutable_revision_before_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_DISABLE_XET, "1")
    imported: list[str] = []

    class _BoomHub:
        def __getattr__(self, name: str) -> Any:
            imported.append(name)
            raise AssertionError("Hub client must not be used for mutable revision")

    monkeypatch.setitem(sys.modules, "huggingface_hub", _BoomHub())
    with pytest.raises(ValueError, match="immutable commit"):
        download_one_file(
            repo_id="org/model",
            remote_path="a.bin",
            destination=tmp_path / "a.bin",
            revision="main",
        )
    assert imported == []


def test_download_one_file_passes_exact_commit_to_hub_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hub client must see HF_HUB_DISABLE_XET=1 and the exact pinned commit."""
    monkeypatch.setenv(ENV_DISABLE_XET, "1")
    dest = tmp_path / "shard.bin"
    seen: dict[str, Any] = {}
    commit = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    def fake_hf_hub_download(**kwargs: Any) -> str:
        seen["env"] = os.environ.get(ENV_DISABLE_XET)
        seen["kwargs"] = kwargs
        dest.write_bytes(b"hub-bytes")
        return str(dest)

    fake_hub = MagicMock()
    fake_hub.hf_hub_download = fake_hf_hub_download
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)

    result = download_one_file(
        repo_id="org/model",
        remote_path="shard.bin",
        destination=dest,
        revision=commit,
    )

    assert result == dest
    assert dest.read_bytes() == b"hub-bytes"
    assert seen["env"] == "1"
    assert seen["kwargs"]["repo_id"] == "org/model"
    assert seen["kwargs"]["filename"] == "shard.bin"
    assert seen["kwargs"]["revision"] == commit
    assert seen["kwargs"]["local_dir"] == str(tmp_path)


def test_worker_main_propagates_download_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENV_DISABLE_XET, "1")

    def boom(**kwargs: Any) -> str:
        raise RuntimeError("simulated hub failure")

    fake_hub = MagicMock()
    fake_hub.hf_hub_download = boom
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hub)

    code = worker_main(
        [
            "--repo-id",
            "org/model",
            "--remote-path",
            "a.bin",
            "--destination",
            str(tmp_path / "a.bin"),
            "--revision",
            PINNED_COMMIT,
        ]
    )
    assert code == 1


def test_start_sets_xet_disabled_only_in_child_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_DISABLE_XET, raising=False)
    captured: dict[str, Any] = {}
    commit = "cccccccccccccccccccccccccccccccccccccccc"

    def fake_popen(cmd: list[str], **kwargs: Any) -> MagicMock:
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        captured["stdout"] = kwargs.get("stdout")
        captured["stderr"] = kwargs.get("stderr")
        proc = MagicMock()
        proc.pid = 4242
        proc.returncode = None
        proc.poll.return_value = None
        proc.wait.return_value = 0
        return proc

    monkeypatch.setattr(http_transfer.subprocess, "Popen", fake_popen)

    dest = tmp_path / "a.bin"
    handle = HttpTransfer().start(
        repo_id="org/model",
        remote_path="a.bin",
        destination=dest,
        revision=commit,
        token="hf_test_token",
    )

    assert ENV_DISABLE_XET not in os.environ
    assert captured["env"][ENV_DISABLE_XET] == "1"
    assert captured["env"]["HF_TOKEN"] == "hf_test_token"
    assert captured["env"]["HF_HUB_ENABLE_HF_TRANSFER"] == "0"
    assert captured["stdout"] is subprocess.DEVNULL
    assert captured["stderr"] is not None
    assert hasattr(captured["stderr"], "read")
    assert captured["stderr"] is not subprocess.PIPE
    assert "-m" in captured["cmd"]
    assert "hf_pull.infrastructure.http_transfer" in captured["cmd"]
    assert captured["cmd"][captured["cmd"].index("--revision") + 1] == commit
    assert isinstance(handle, HttpTransferHandle)
    assert handle.destination == dest
    assert handle.staged_path == dest


def test_start_rejects_omitted_or_mutable_revision_before_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adapter must not start a worker when revision is missing or mutable."""
    spawned = {"count": 0}

    def fake_popen(*args: Any, **kwargs: Any) -> MagicMock:
        spawned["count"] += 1
        raise AssertionError("worker must not spawn for invalid revision")

    monkeypatch.setattr(http_transfer.subprocess, "Popen", fake_popen)
    dest = tmp_path / "a.bin"

    with pytest.raises(TypeError):
        HttpTransfer().start(  # type: ignore[call-arg]
            repo_id="org/model",
            remote_path="a.bin",
            destination=dest,
        )
    with pytest.raises(ValueError, match="immutable commit"):
        HttpTransfer().start(
            repo_id="org/model",
            remote_path="a.bin",
            destination=dest,
            revision="main",
        )
    with pytest.raises(ValueError, match="immutable commit"):
        HttpTransfer().transfer(
            repo_id="org/model",
            remote_path="a.bin",
            destination=dest,
            revision="main",
        )
    assert spawned["count"] == 0


def test_transfer_raises_on_nonzero_worker_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_popen(cmd: list[str], **kwargs: Any) -> MagicMock:
        stderr = kwargs.get("stderr")
        if stderr is not None:
            stderr.write(b"http transfer failed: boom\n")
            stderr.flush()
        proc = MagicMock()
        proc.pid = 7
        proc.returncode = 1
        proc.poll.return_value = 1
        proc.wait.return_value = 1
        return proc

    monkeypatch.setattr(http_transfer.subprocess, "Popen", fake_popen)

    with pytest.raises(HttpTransferError, match="exit 1.*boom"):
        HttpTransfer().transfer(
            repo_id="org/model",
            remote_path="a.bin",
            destination=tmp_path / "a.bin",
            revision=PINNED_COMMIT,
        )


def test_handle_exposes_progress_artifact_and_termination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = "big.bin"
    dest = tmp_path / remote
    cache = tmp_path / ".cache" / "huggingface" / "download"
    prefix = incomplete_artifact_prefix(remote)
    incomplete = cache / f"{prefix}.etag.incomplete"

    script = f"""
import time
from pathlib import Path
cache = Path({str(cache)!r})
cache.mkdir(parents=True, exist_ok=True)
path = Path({str(incomplete)!r})
path.write_bytes(b"x")
time.sleep(30)
"""

    monkeypatch.setattr(
        HttpTransfer,
        "_worker_command",
        lambda self, **kwargs: [sys.executable, "-c", script],
    )

    handle = HttpTransfer().start(
        repo_id="org/model",
        remote_path=remote,
        destination=dest,
        revision=PINNED_COMMIT,
    )
    try:
        deadline = time.time() + 5
        while time.time() < deadline:
            if incomplete.is_file():
                break
            time.sleep(0.05)
        assert incomplete.is_file()
        assert handle.staged_path == incomplete
        assert handle.poll() is None
        handle.terminate()
        code = handle.wait(timeout=5)
        assert code is not None
        assert handle.poll() is not None
    finally:
        if handle.poll() is None:
            handle.kill()
            handle.wait(timeout=5)


def test_transfer_one_file_invocation_with_stubbed_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "ok.bin"
    script = f"""
from pathlib import Path
Path({str(dest)!r}).write_bytes(b"complete")
"""
    monkeypatch.setattr(
        HttpTransfer,
        "_worker_command",
        lambda self, **kwargs: [sys.executable, "-c", script],
    )
    # Parent must remain untouched even if child env sets the flag.
    monkeypatch.delenv(ENV_DISABLE_XET, raising=False)

    HttpTransfer().transfer(
        repo_id="org/model",
        remote_path="ok.bin",
        destination=dest,
        revision=PINNED_COMMIT,
    )
    assert dest.read_bytes() == b"complete"
    assert ENV_DISABLE_XET not in os.environ


def test_subprocess_worker_env_has_xet_disabled_before_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real child process: flag is present before huggingface_hub would import."""
    monkeypatch.delenv(ENV_DISABLE_XET, raising=False)
    probe = tmp_path / "probe.txt"
    # Minimal stand-in for the worker preamble: read env, never hit the network.
    cmd = [
        sys.executable,
        "-c",
        "import os, sys\n"
        f"open({str(probe)!r}, 'w').write(os.environ.get('HF_HUB_DISABLE_XET', ''))\n"
        "sys.exit(0 if os.environ.get('HF_HUB_DISABLE_XET') == '1' else 2)\n",
    ]
    env = HttpTransfer()._child_env(token=None)
    completed = subprocess.run(cmd, env=env, check=False)
    assert completed.returncode == 0
    assert probe.read_text(encoding="utf-8") == "1"
    assert ENV_DISABLE_XET not in os.environ


def _pipe_flood_worker_script(dest: Path, *, exit_code: int = 0) -> str:
    """Worker that writes well past a typical OS pipe buffer, then exits.

    Pipe buffers are commonly ~64 KiB; flood both stdout and stderr so an
    undrained PIPE handle would deadlock before the process can exit.
    """
    return f"""
import sys
from pathlib import Path
blob = "x" * (256 * 1024)
for _ in range(8):
    sys.stdout.write(blob)
    sys.stdout.flush()
    sys.stderr.write(blob)
    sys.stderr.flush()
Path({str(dest)!r}).write_bytes(b"complete")
sys.stderr.write("worker-done-marker\\n")
sys.stderr.flush()
raise SystemExit({exit_code})
"""


def test_transfer_completes_when_worker_floods_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocking transfer must not hang when the worker floods stdout/stderr."""
    dest = tmp_path / "ok.bin"
    script = _pipe_flood_worker_script(dest, exit_code=0)
    monkeypatch.setattr(
        HttpTransfer,
        "_worker_command",
        lambda self, **kwargs: [sys.executable, "-c", script],
    )
    monkeypatch.delenv(ENV_DISABLE_XET, raising=False)

    HttpTransfer().transfer(
        repo_id="org/model",
        remote_path="ok.bin",
        destination=dest,
        revision=PINNED_COMMIT,
    )
    assert dest.read_bytes() == b"complete"


def test_start_poll_wait_completes_when_worker_floods_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """start/poll/wait must not hang when the worker floods stdout/stderr."""
    dest = tmp_path / "ok.bin"
    script = _pipe_flood_worker_script(dest, exit_code=0)
    monkeypatch.setattr(
        HttpTransfer,
        "_worker_command",
        lambda self, **kwargs: [sys.executable, "-c", script],
    )

    handle = HttpTransfer().start(
        repo_id="org/model",
        remote_path="ok.bin",
        destination=dest,
        revision=PINNED_COMMIT,
    )
    try:
        deadline = time.time() + 15
        while handle.poll() is None:
            if time.time() > deadline:
                handle.kill()
                handle.wait(timeout=5)
                pytest.fail(
                    "worker did not exit — undrained output likely blocked the pipe"
                )
            time.sleep(0.05)
        assert handle.poll() == 0
        assert dest.read_bytes() == b"complete"
        assert "worker-done-marker" in handle.stderr_text()
    finally:
        if handle.poll() is None:
            handle.kill()
            handle.wait(timeout=5)


def test_transfer_preserves_stderr_diagnostics_after_flood(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure details remain available even when stderr exceeded a pipe buffer."""
    dest = tmp_path / "fail.bin"
    script = _pipe_flood_worker_script(dest, exit_code=1)
    monkeypatch.setattr(
        HttpTransfer,
        "_worker_command",
        lambda self, **kwargs: [sys.executable, "-c", script],
    )

    with pytest.raises(HttpTransferError, match="worker-done-marker"):
        HttpTransfer().transfer(
            repo_id="org/model",
            remote_path="fail.bin",
            destination=dest,
            revision=PINNED_COMMIT,
        )
