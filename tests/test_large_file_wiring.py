"""Large-file path: runtime wiring of the isolated curl worker."""

from __future__ import annotations

import os
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from hf_pull.application import transfer_one_file as transfer_mod
from hf_pull.application.transfer_claims import OperationCancelledError
from hf_pull.application.transfer_one_file import transfer_one_file
from hf_pull.domain.path_policy import TRANSFER_PATH_LARGE_FILE, PathPolicy
from hf_pull.infrastructure.large_file_transfer import (
    LargeFileTransfer,
    LargeFileTransferHandle,
    range_temp_paths,
)

REPO = "org/model"
REV = "a" * 40
PAYLOAD = bytes(range(256)) * 400

# Fake curl: serves FAKE_CURL_SRC, honours --range/--dump-header/--output,
# prints the HTTP status like ``--write-out %{http_code}``. FAKE_CURL_HANG
# makes it write one byte then sleep, recording its pid in FAKE_CURL_PID.
_FAKE_CURL = f"""#!{sys.executable}
import os, sys, time
args = sys.argv[1:]
def opt(name):
    return args[args.index(name) + 1] if name in args else None
data = open(os.environ["FAKE_CURL_SRC"], "rb").read()
out = opt("--output")
rng = opt("--range")
hdr = opt("--dump-header")
with open(os.environ["FAKE_CURL_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if os.environ.get("FAKE_CURL_HANG"):
    open(os.environ["FAKE_CURL_PID"], "w").write(str(os.getpid()))
    with open(out, "wb") as f:
        f.write(data[:1])
        f.flush()
        time.sleep(60)
    sys.exit(0)
if rng:
    start = int(rng.rstrip("-"))
    body = data[start:]
    if hdr:
        open(hdr, "w").write(
            "HTTP/1.1 206 Partial Content\\r\\n"
            f"Content-Range: bytes {{start}}-{{len(data) - 1}}/{{len(data)}}\\r\\n\\r\\n"
        )
    open(out, "wb").write(body)
    sys.stdout.write("206")
else:
    open(out, "wb").write(data)
    sys.stdout.write("200")
"""


@pytest.fixture
def fake_curl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(_FAKE_CURL, encoding="utf-8")
    curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
    src = tmp_path / "source.bin"
    src.write_bytes(PAYLOAD)
    log = tmp_path / "curl.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_CURL_SRC", str(src))
    monkeypatch.setenv("FAKE_CURL_LOG", str(log))
    return {"curl": curl, "log": log, "pid": tmp_path / "curl.pid"}


def _run(destination: Path, **kw: Any) -> Any:
    return transfer_one_file(
        repo_id=REPO,
        relative_path="weights/big.safetensors",
        transfer_path=TRANSFER_PATH_LARGE_FILE,
        destination=destination,
        expected_size=len(PAYLOAD),
        revision=REV,
        poll_interval_seconds=0.05,
        **kw,
    )


def test_policy_routes_oversized_files_to_large_file_path() -> None:
    policy = PathPolicy(threshold_bytes=1000)
    assert policy.select_path(999) == "http"
    assert policy.select_path(1000) == TRANSFER_PATH_LARGE_FILE


def test_default_worker_starts_curl_with_pinned_resolve_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_start(self: LargeFileTransfer, **kw: Any) -> Any:
        calls.append(kw)
        return "handle"

    monkeypatch.setattr(LargeFileTransfer, "start", fake_start)
    monkeypatch.delenv("HF_ENDPOINT", raising=False)
    handle = transfer_mod._start_default_worker(
        repo_id=REPO,
        relative_path="weights/big file.safetensors",
        transfer_path="large_file",
        destination=tmp_path / "big.part",
        kwargs={"revision": REV, "expected_size": 123, "token": "tok"},
    )
    assert handle == "handle"
    assert calls == [
        {
            "url": f"https://huggingface.co/{REPO}/resolve/{REV}/weights/big%20file.safetensors",
            "destination": tmp_path / "big.part",
            "expected_size": 123,
            "token": "tok",
        }
    ]


def test_default_worker_refuses_mutable_revision(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="immutable commit"):
        transfer_mod._start_default_worker(
            repo_id=REPO,
            relative_path="big.bin",
            transfer_path="large_file",
            destination=tmp_path / "big.part",
            kwargs={"revision": "main", "expected_size": 1},
        )


def test_large_file_transfer_downloads_through_worker(
    tmp_path: Path, fake_curl: dict[str, Path]
) -> None:
    destination = tmp_path / "model" / "big.safetensors.part"
    progress: list[int] = []
    result = _run(destination, on_progress=progress.append)
    assert result.outcome == "complete"
    assert destination.read_bytes() == PAYLOAD
    assert not LargeFileTransfer.staged_path(destination).exists()
    assert progress and progress[-1] == len(PAYLOAD)
    log = fake_curl["log"].read_text(encoding="utf-8")
    assert f"/{REPO}/resolve/{REV}/weights/big.safetensors" in log


def test_large_file_transfer_resumes_and_drops_stale_chunk(
    tmp_path: Path, fake_curl: dict[str, Path]
) -> None:
    destination = tmp_path / "model" / "big.safetensors.part"
    destination.parent.mkdir(parents=True)
    staged = LargeFileTransfer.staged_path(destination)
    staged.write_bytes(PAYLOAD[:1000])
    stale = staged.with_name(staged.name + ".range-old.chunk")
    stale.write_bytes(b"x" * 50)

    result = _run(destination)
    assert result.outcome == "complete"
    assert destination.read_bytes() == PAYLOAD
    assert not stale.exists()
    assert range_temp_paths(staged) == []
    assert "--range 1000-" in fake_curl["log"].read_text(encoding="utf-8")


def test_progress_counts_staged_and_range_chunk(tmp_path: Path) -> None:
    destination = tmp_path / "big.part"
    staged = LargeFileTransfer.staged_path(destination)
    staged.write_bytes(b"a" * 100)
    staged.with_name(staged.name + ".range-1.chunk").write_bytes(b"b" * 40)
    staged.with_name(staged.name + ".hdr-1.hdr").write_bytes(b"c" * 7)

    class _Done:
        pid = 0
        returncode = 0

        def poll(self) -> int:
            return 0

    handle = LargeFileTransferHandle(_process=_Done(), destination=destination)  # type: ignore[arg-type]
    assert handle.progress_size() == 140


def test_cancel_stops_worker_and_curl(
    tmp_path: Path, fake_curl: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CURL_HANG", "1")
    monkeypatch.setenv("FAKE_CURL_PID", str(fake_curl["pid"]))
    destination = tmp_path / "model" / "big.safetensors.part"
    cancel = threading.Event()

    def cancel_once_curl_runs() -> None:
        deadline = time.monotonic() + 10
        while not fake_curl["pid"].exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        cancel.set()

    threading.Thread(target=cancel_once_curl_runs, daemon=True).start()
    with pytest.raises(OperationCancelledError):
        _run(destination, should_cancel=cancel.is_set)

    curl_pid = int(fake_curl["pid"].read_text())
    deadline = time.monotonic() + 5
    alive = True
    while alive and time.monotonic() < deadline:
        try:
            os.kill(curl_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
    assert not alive, "curl kept running after Cancel"
    # The partial stays for the next attempt to resume.
    assert LargeFileTransfer.staged_path(destination).exists()


def test_start_fails_fast_without_curl(tmp_path: Path) -> None:
    from hf_pull.infrastructure.large_file_transfer import CurlUnavailableError

    with pytest.raises(CurlUnavailableError):
        LargeFileTransfer(curl_path="/nonexistent/curl").start(
            url="https://example.invalid/a.bin",
            destination=tmp_path / "a.part",
        )
