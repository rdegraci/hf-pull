"""LargeFileTransfer: curl range-request fallback against a local HTTP fixture."""

from __future__ import annotations

import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

import pytest

from hf_pull.infrastructure.large_file_transfer import (
    TRANSFER_PATH,
    CurlTransferError,
    CurlUnavailableError,
    LargeFileTransfer,
)


PAYLOAD = b"abcdefghijklmnopqrstuvwxyz0123456789"  # 36 bytes


class _HubHandler(BaseHTTPRequestHandler):
    """Hub resolve stand-in: auth check then redirect to a different origin."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        del format, args

    def do_GET(self) -> None:  # noqa: N802
        state: dict[str, object] = self.server.state  # type: ignore[attr-defined]
        if urlparse(self.path).path != "/hub/file.bin":
            self.send_error(404, "not found")
            return
        auth = self.headers.get("Authorization")
        expected = state.get("require_auth")
        if expected and auth != expected:
            self.send_error(401, "unauthorized")
            return
        state["hub_saw_auth"] = auth
        self.send_response(302)
        self.send_header("Location", str(state["cdn_url"]))
        self.send_header("Content-Length", "0")
        self.end_headers()


class _CdnHandler(BaseHTTPRequestHandler):
    """CDN stand-in with optional Range support."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        del format, args

    def do_GET(self) -> None:  # noqa: N802
        state: dict[str, object] = self.server.state  # type: ignore[attr-defined]
        if urlparse(self.path).path != "/cdn/file.bin":
            self.send_error(404, "not found")
            return

        # Different origin from Hub: Authorization must not be present.
        state["cdn_saw_auth"] = self.headers.get("Authorization")
        if state.get("fail_cdn"):
            self.send_error(500, "cdn failure")
            return

        body = bytes(state["payload"])
        ignore_range = bool(state.get("ignore_range"))
        range_header = self.headers.get("Range")

        if range_header and not ignore_range:
            start = _parse_range_start(range_header)
            if start is None or start < 0 or start > len(body):
                self.send_error(416, "invalid range")
                return

            remaining = len(body) - start
            mode = state.get("range_fault")

            if mode == "wrong_offset":
                # Same body length as a correct resume, but Content-Range
                # starts at 0 so a naive append would pass a final size check
                # while corrupting the staged prefix.
                wrong_start = 0
                chunk = body[wrong_start : wrong_start + remaining]
                end = wrong_start + remaining - 1
                self.send_response(206)
                self.send_header(
                    "Content-Range", f"bytes {wrong_start}-{end}/{len(body)}"
                )
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(chunk)
                return

            if mode == "omit_content_range":
                chunk = body[start:]
                self.send_response(206)
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(chunk)
                return

            if mode == "inconsistent_meta":
                # Claim a span that matches remaining bytes, but send a
                # shorter body so metadata and body disagree.
                chunk = body[start : start + max(remaining - 1, 0)]
                end = len(body) - 1
                self.send_response(206)
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{len(body)}"
                )
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(chunk)
                return

            chunk = body[start:]
            end = len(body) - 1 if chunk else start - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(chunk)
            return

        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(body)


def _parse_range_start(header: str) -> int | None:
    header = header.strip()
    if not header.startswith("bytes="):
        return None
    spec = header[len("bytes=") :]
    if "-" not in spec:
        return None
    start_s, _sep, _end_s = spec.partition("-")
    try:
        return int(start_s)
    except ValueError:
        return None


def _start_server(
    host: str,
    handler: type[BaseHTTPRequestHandler],
    state: dict[str, object],
) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    server = ThreadingHTTPServer((host, 0), handler)
    server.state = state  # type: ignore[attr-defined]
    _bound_host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, base


@pytest.fixture
def http_fixture() -> Iterator[dict[str, object]]:
    """Two origins for auth stripping: Hub as 127.0.0.1, CDN advertised as localhost.

    Both sockets bind on 127.0.0.1; the CDN Location host differs so curl will
    not forward Authorization across the redirect (same as Hub→CDN).
    """
    state: dict[str, object] = {
        "payload": PAYLOAD,
        "ignore_range": False,
        "fail_cdn": False,
        "range_fault": None,
        "require_auth": None,
        "hub_saw_auth": None,
        "cdn_saw_auth": None,
        "cdn_url": "",
        "hub_url": "",
    }
    cdn_server, cdn_thread, cdn_base = _start_server("127.0.0.1", _CdnHandler, state)
    hub_server, hub_thread, hub_base = _start_server("127.0.0.1", _HubHandler, state)
    cdn_port = urlparse(cdn_base).port
    state["cdn_url"] = f"http://localhost:{cdn_port}/cdn/file.bin"
    state["hub_url"] = f"{hub_base}/hub/file.bin"
    try:
        yield state
    finally:
        for server, thread in (
            (hub_server, hub_thread),
            (cdn_server, cdn_thread),
        ):
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def test_transfer_path_label():
    assert LargeFileTransfer.transfer_path == "curl-range"
    assert TRANSFER_PATH == "curl-range"


def test_missing_curl_raises(tmp_path: Path):
    xfer = LargeFileTransfer(curl_path=str(tmp_path / "no-such-curl"))
    with pytest.raises(CurlUnavailableError, match="curl"):
        xfer.transfer(
            url="http://127.0.0.1:9/missing",
            destination=tmp_path / "out.bin",
        )
    assert not (tmp_path / "out.bin").exists()


def test_full_download_via_local_fixture(http_fixture: dict[str, object], tmp_path: Path):
    dest = tmp_path / "model" / "file.bin"
    LargeFileTransfer().transfer(
        url=str(http_fixture["cdn_url"]),
        destination=dest,
        expected_size=len(PAYLOAD),
    )
    assert dest.read_bytes() == PAYLOAD
    assert not LargeFileTransfer.staged_path(dest).exists()


def test_resume_from_partial_staged_file(
    http_fixture: dict[str, object], tmp_path: Path
):
    dest = tmp_path / "file.bin"
    staged = LargeFileTransfer.staged_path(dest)
    partial = PAYLOAD[:10]
    staged.write_bytes(partial)

    LargeFileTransfer().transfer(
        url=str(http_fixture["cdn_url"]),
        destination=dest,
        expected_size=len(PAYLOAD),
    )
    assert dest.read_bytes() == PAYLOAD
    assert not staged.exists()


def test_ignored_range_replaces_staged_never_appends(
    http_fixture: dict[str, object], tmp_path: Path
):
    http_fixture["ignore_range"] = True
    dest = tmp_path / "file.bin"
    staged = LargeFileTransfer.staged_path(dest)
    # Corrupt/partial prefix that must not be kept if we wrongly appended.
    staged.write_bytes(b"PARTIAL!!")

    LargeFileTransfer().transfer(
        url=str(http_fixture["cdn_url"]),
        destination=dest,
        expected_size=len(PAYLOAD),
    )
    assert dest.read_bytes() == PAYLOAD
    assert not dest.read_bytes().startswith(b"PARTIAL!!")


def test_failed_attempt_leaves_destination_untouched(
    http_fixture: dict[str, object], tmp_path: Path
):
    http_fixture["fail_cdn"] = True
    dest = tmp_path / "file.bin"
    original = b"already-complete-marker"
    dest.write_bytes(original)

    with pytest.raises(CurlTransferError):
        LargeFileTransfer().transfer(
            url=str(http_fixture["cdn_url"]),
            destination=dest,
            expected_size=len(PAYLOAD),
        )

    assert dest.read_bytes() == original


def test_failed_fresh_attempt_does_not_create_destination(
    http_fixture: dict[str, object], tmp_path: Path
):
    http_fixture["fail_cdn"] = True
    dest = tmp_path / "file.bin"

    with pytest.raises(CurlTransferError):
        LargeFileTransfer().transfer(
            url=str(http_fixture["cdn_url"]),
            destination=dest,
        )

    assert not dest.exists()


def test_hub_redirect_does_not_forward_token_to_cdn(
    http_fixture: dict[str, object], tmp_path: Path
):
    token = "hf_test_token_not_for_cdn"
    http_fixture["require_auth"] = f"Bearer {token}"
    dest = tmp_path / "file.bin"

    LargeFileTransfer(token=token).transfer(
        url=str(http_fixture["hub_url"]),
        destination=dest,
        expected_size=len(PAYLOAD),
    )

    assert dest.read_bytes() == PAYLOAD
    assert http_fixture["hub_saw_auth"] == f"Bearer {token}"
    assert http_fixture["cdn_saw_auth"] is None


def test_token_not_exposed_in_logged_argv(
    http_fixture: dict[str, object],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    token = "hf_super_secret_token_value"
    http_fixture["require_auth"] = f"Bearer {token}"
    dest = tmp_path / "file.bin"

    with caplog.at_level(logging.INFO, logger="hf_pull.infrastructure.large_file_transfer"):
        LargeFileTransfer(token=token).transfer(
            url=str(http_fixture["hub_url"]),
            destination=dest,
            expected_size=len(PAYLOAD),
        )

    joined = " ".join(r.getMessage() for r in caplog.records)
    assert token not in joined
    assert "Authorization" not in joined or "<curl-config>" in joined
    assert "--location-trusted" not in joined


def test_argv_never_uses_location_trusted():
    xfer = LargeFileTransfer()
    argv = xfer._base_argv("/usr/bin/curl")
    assert "--location" in argv
    assert "--location-trusted" not in argv


def test_size_mismatch_raises_after_download(
    http_fixture: dict[str, object], tmp_path: Path
):
    dest = tmp_path / "file.bin"
    with pytest.raises(CurlTransferError, match="expected"):
        LargeFileTransfer().transfer(
            url=str(http_fixture["cdn_url"]),
            destination=dest,
            expected_size=len(PAYLOAD) + 5,
        )
    assert not dest.exists()


def test_resume_rejects_wrong_offset_content_range(
    http_fixture: dict[str, object], tmp_path: Path
):
    """Wrong-offset 206 with correct remaining length must not append."""
    http_fixture["range_fault"] = "wrong_offset"
    dest = tmp_path / "file.bin"
    staged = LargeFileTransfer.staged_path(dest)
    partial = PAYLOAD[:10]
    staged.write_bytes(partial)

    with pytest.raises(CurlTransferError, match="Content-Range start"):
        LargeFileTransfer().transfer(
            url=str(http_fixture["cdn_url"]),
            destination=dest,
            expected_size=len(PAYLOAD),
        )

    assert staged.read_bytes() == partial
    assert not dest.exists()


def test_resume_rejects_missing_content_range(
    http_fixture: dict[str, object], tmp_path: Path
):
    http_fixture["range_fault"] = "omit_content_range"
    dest = tmp_path / "file.bin"
    staged = LargeFileTransfer.staged_path(dest)
    partial = PAYLOAD[:10]
    staged.write_bytes(partial)

    with pytest.raises(CurlTransferError, match="missing Content-Range"):
        LargeFileTransfer().transfer(
            url=str(http_fixture["cdn_url"]),
            destination=dest,
            expected_size=len(PAYLOAD),
        )

    assert staged.read_bytes() == partial
    assert not dest.exists()


def test_resume_rejects_inconsistent_content_range_meta(
    http_fixture: dict[str, object], tmp_path: Path
):
    http_fixture["range_fault"] = "inconsistent_meta"
    dest = tmp_path / "file.bin"
    staged = LargeFileTransfer.staged_path(dest)
    partial = PAYLOAD[:10]
    staged.write_bytes(partial)

    with pytest.raises(CurlTransferError, match="span"):
        LargeFileTransfer().transfer(
            url=str(http_fixture["cdn_url"]),
            destination=dest,
            expected_size=len(PAYLOAD),
        )

    assert staged.read_bytes() == partial
    assert not dest.exists()
