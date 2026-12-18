"""LargeFileTransfer: oversized-file fallback via HTTP range-request curl.

Documented fallback (this slice)
--------------------------------
Prerequisite
  System ``curl`` must be on ``PATH`` (or passed as ``curl_path``). No other
  large-file tool is required for this path.

Method
  One isolated ``curl`` process, one TCP connection, writing to a staged
  ``*.part`` file beside the final destination. Hub resolve/CDN URLs are
  treated as ordinary HTTP endpoints (no Xet reimplementation).

Continuation
  When a staged ``*.part`` already has ``N`` bytes, the next attempt requests
  ``Range: bytes=N-``. A ``206 Partial Content`` body is appended to the
  staged file only after the final response ``Content-Range`` is validated
  against the requested offset, the received body length, and the object
  size (range must reach the end of the object). A successful transfer
  renames the staged file onto ``destination``.

Ignored / invalid range
  If a resume request receives ``200 OK`` (server ignored ``Range``), the
  full response body replaces the staged file — it is never appended onto
  the partial. Missing, unparseable, or inconsistent ``Content-Range``
  metadata (wrong start, body length mismatch, or range that does not
  reach the object end) aborts without appending. Other unexpected
  statuses also abort without appending.

Unavailable curl
  Missing ``curl`` raises :class:`CurlUnavailableError` before any network
  work. Failed curl attempts raise :class:`CurlTransferError` and leave the
  final destination untouched (only the staged file may change).

Auth and redirects
  Optional ``HF_TOKEN`` / ``token`` is sent as ``Authorization: Bearer …`` on
  the initial Hub request via a temporary curl config file (never logged).
  Redirects use ``--location`` without ``--location-trusted``, so curl does
  not forward ``Authorization`` to a different CDN origin.

Isolated worker
  :meth:`LargeFileTransfer.start` runs one transfer in a separate Python
  process (``python -m hf_pull.infrastructure.large_file_transfer``) in its
  own process group, so the download runner can watch growth, terminate on a
  hang or Cancel, and kill curl with it. The token reaches the worker only
  through its environment, never its argument list.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Sequence

logger = logging.getLogger(__name__)

# Documented transfer-path label for UI / logs.
TRANSFER_PATH = "curl-range"

_STAGED_SUFFIX = ".part"
_CHUNK_INFIX = ".range-"
_CHUNK_SUFFIX = ".chunk"
_HEADER_INFIX = ".hdr-"
_HEADER_SUFFIX = ".hdr"
_WRITE_OUT = "%{http_code}"
_CONTENT_RANGE_RE = re.compile(
    r"bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$",
    re.IGNORECASE,
)


def range_temp_paths(staged: Path) -> list[Path]:
    """Return resume chunk and header temp files that belong to ``staged``."""
    staged = Path(staged)
    if not staged.parent.is_dir():
        return []
    patterns = (
        f"{staged.name}{_CHUNK_INFIX}*{_CHUNK_SUFFIX}",
        f"{staged.name}{_HEADER_INFIX}*{_HEADER_SUFFIX}",
    )
    found: list[Path] = []
    for pattern in patterns:
        found.extend(p for p in staged.parent.glob(pattern) if p.is_file())
    return found


def _size_or_zero(path: Path) -> int:
    try:
        return int(path.stat().st_size) if path.is_file() else 0
    except OSError:
        return 0


class LargeFileTransferError(Exception):
    """Base error for the large-file curl fallback."""


class CurlUnavailableError(LargeFileTransferError):
    """Raised when the system curl binary cannot be found."""


class CurlTransferError(LargeFileTransferError):
    """Raised when a curl attempt fails or returns an unsafe response."""


class LargeFileTransfer:
    """Transfer one file at or above the threshold using a documented fallback:
    stabilized Xet, aria2c, or HTTP range-request curl. Treat resolve/CDN URLs
    as ordinary large-file endpoints without reimplementing Xet or opening
    excessive connections.

    This module implements the **curl range-request** fallback only.
    """

    transfer_path = TRANSFER_PATH

    def __init__(
        self,
        *,
        curl_path: str | None = None,
        token: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        """Configure curl discovery and optional Hub auth.

        Parameters
        ----------
        curl_path:
            Explicit path to ``curl``. When omitted, ``PATH`` is searched.
        token:
            Hub bearer token. When omitted, ``HF_TOKEN`` from the process
            environment is used if set.
        timeout_seconds:
            Optional overall curl ``--max-time`` in seconds.
        """
        self._curl_path = curl_path
        self._token = token
        self._timeout_seconds = timeout_seconds

    def transfer(
        self,
        *,
        url: str,
        destination: Path,
        expected_size: int | None = None,
        token: str | None = None,
    ) -> None:
        """Download one oversized file via system curl (single connection).

        Writes through a staged ``destination`` + ``.part`` file. On success
        the staged file is renamed onto ``destination``. Failures do not
        modify ``destination``.
        """
        curl = self._resolve_curl()
        dest = Path(destination)
        staged = self.staged_path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # A terminated attempt can leave its range chunk behind; it may be
        # tens of GB, so drop it before starting another.
        for leftover in range_temp_paths(staged):
            self._unlink_if_exists(leftover)

        auth_token = token if token is not None else self._token
        if auth_token is None:
            auth_token = os.environ.get("HF_TOKEN") or None
        if auth_token is not None:
            auth_token = auth_token.strip() or None

        offset = staged.stat().st_size if staged.is_file() else 0
        if expected_size is not None and offset > expected_size:
            raise CurlTransferError(
                f"staged file larger than expected size "
                f"({offset} > {expected_size}): {staged}"
            )
        if expected_size is not None and offset == expected_size and offset > 0:
            self._finalize(staged, dest)
            return

        if offset == 0:
            http_code = self._curl_full(
                curl=curl,
                url=url,
                staged=staged,
                token=auth_token,
            )
            if http_code not in (200, 206):
                self._unlink_if_exists(staged)
                raise CurlTransferError(
                    f"curl returned HTTP {http_code} for initial download"
                )
        else:
            http_code = self._curl_resume(
                curl=curl,
                url=url,
                staged=staged,
                offset=offset,
                token=auth_token,
            )
            # _curl_resume appends only on 206; replaces on 200; else errors.

        final_size = staged.stat().st_size if staged.is_file() else 0
        if expected_size is not None and final_size != expected_size:
            raise CurlTransferError(
                f"downloaded size {final_size} != expected {expected_size}"
            )
        if final_size == 0 and (expected_size is None or expected_size > 0):
            raise CurlTransferError("download produced an empty staged file")

        self._finalize(staged, dest)
        logger.info(
            "large_file_transfer path=%s destination=%s bytes=%s",
            TRANSFER_PATH,
            dest,
            final_size,
        )

    @staticmethod
    def staged_path(destination: Path) -> Path:
        """Return the staged partial path for ``destination``."""
        return Path(destination).with_name(Path(destination).name + _STAGED_SUFFIX)

    def _resolve_curl(self) -> str:
        if self._curl_path:
            path = Path(self._curl_path)
            if not path.is_file() or not os.access(path, os.X_OK):
                raise CurlUnavailableError(
                    f"curl not executable at configured path: {self._curl_path}"
                )
            return str(path)
        found = shutil.which("curl")
        if not found:
            raise CurlUnavailableError(
                "curl is required for oversized-file transfers but was not "
                "found on PATH"
            )
        return found

    def _curl_full(
        self,
        *,
        curl: str,
        url: str,
        staged: Path,
        token: str | None,
    ) -> int:
        """Fetch from byte 0 into ``staged`` (create/truncate)."""
        self._unlink_if_exists(staged)
        argv = self._base_argv(curl)
        argv.extend(["--output", str(staged), url])
        return self._run_curl(argv, token=token, url=url)

    def _curl_resume(
        self,
        *,
        curl: str,
        url: str,
        staged: Path,
        offset: int,
        token: str | None,
    ) -> int:
        """Resume from ``offset``.

        ``206`` → validate ``Content-Range``, then append range body to staged.
        ``200`` → replace staged with full body (range ignored; never append).
        Anything else → error; staged left unchanged.
        """
        with tempfile.NamedTemporaryFile(
            prefix=f"{staged.name}{_CHUNK_INFIX}",
            suffix=_CHUNK_SUFFIX,
            dir=str(staged.parent),
            delete=False,
        ) as tmp:
            chunk_path = Path(tmp.name)

        header_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix=f"{staged.name}{_HEADER_INFIX}",
                suffix=_HEADER_SUFFIX,
                dir=str(staged.parent),
                delete=False,
            ) as hdr:
                header_path = Path(hdr.name)

            argv = self._base_argv(curl)
            argv.extend(
                [
                    "--range",
                    f"{offset}-",
                    "--dump-header",
                    str(header_path),
                    "--output",
                    str(chunk_path),
                    url,
                ]
            )
            http_code = self._run_curl(argv, token=token, url=url)

            if http_code == 206:
                self._validate_partial_content(
                    dump_path=header_path,
                    offset=offset,
                    body_path=chunk_path,
                )
                self._append_chunk(staged, chunk_path)
                return 206
            if http_code == 200:
                # Server ignored Range: body is the full object from byte 0.
                # Replace staged; never append onto the partial.
                chunk_path.replace(staged)
                logger.warning(
                    "server ignored Range for %s; replaced staged file "
                    "instead of appending",
                    url,
                )
                return 200
            raise CurlTransferError(
                f"curl resume returned HTTP {http_code}; "
                "refusing to append to staged file"
            )
        finally:
            self._unlink_if_exists(chunk_path)
            if header_path is not None:
                self._unlink_if_exists(header_path)

    def _base_argv(self, curl: str) -> list[str]:
        argv = [
            curl,
            "--fail",
            "--location",  # follow Hub→CDN; do not use --location-trusted
            "--silent",
            "--show-error",
            "--write-out",
            _WRITE_OUT,
        ]
        if self._timeout_seconds is not None:
            argv.extend(["--max-time", str(int(self._timeout_seconds))])
        return argv

    def _run_curl(
        self,
        argv: list[str],
        *,
        token: str | None,
        url: str,
    ) -> int:
        config_path: Path | None = None
        try:
            run_argv = list(argv)
            if token:
                config_path = self._write_auth_config(token)
                # Insert after the curl binary so options apply to the transfer.
                run_argv[1:1] = ["--config", str(config_path)]

            logger.info(
                "large_file_transfer invoking curl path=%s url=%s argv=%s",
                TRANSFER_PATH,
                url,
                self._redact_argv(run_argv, config_path),
            )
            completed = subprocess.run(
                run_argv,
                check=False,
                capture_output=True,
                text=True,
            )
            if completed.returncode != 0:
                err = (completed.stderr or "").strip() or f"exit {completed.returncode}"
                raise CurlTransferError(f"curl failed: {err}")

            code_text = (completed.stdout or "").strip()
            try:
                return int(code_text)
            except ValueError as exc:
                raise CurlTransferError(
                    f"curl write-out was not an HTTP status: {code_text!r}"
                ) from exc
        finally:
            if config_path is not None:
                self._unlink_if_exists(config_path)

    @staticmethod
    def _write_auth_config(token: str) -> Path:
        """Write a curl config that sets Authorization without logging the token.

        Using ``--config`` avoids placing the bearer token on the process
        argument list that appears in session logs.
        """
        fd, name = tempfile.mkstemp(prefix="hf-pull-curl-", suffix=".cfg")
        path = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                # curl config: header = "Authorization: Bearer …"
                safe = token.replace("\\", "\\\\").replace('"', '\\"')
                handle.write(f'header = "Authorization: Bearer {safe}"\n')
            os.chmod(path, 0o600)
        except Exception:
            LargeFileTransfer._unlink_if_exists(path)
            raise
        return path

    @staticmethod
    def _redact_argv(argv: Sequence[str], config_path: Path | None) -> list[str]:
        redacted: list[str] = []
        skip_next = False
        for part in argv:
            if skip_next:
                redacted.append("<curl-config>")
                skip_next = False
                continue
            if part == "--config":
                redacted.append(part)
                skip_next = True
                continue
            if config_path is not None and part == str(config_path):
                redacted.append("<curl-config>")
                continue
            redacted.append(part)
        return redacted

    @staticmethod
    def _read_final_header_block(dump_path: Path) -> str:
        """Return the last HTTP header block from a curl ``--dump-header`` file."""
        text = dump_path.read_bytes().decode("latin-1")
        blocks = [part for part in re.split(r"\r?\n\r?\n", text) if part.strip()]
        if not blocks:
            return ""
        return blocks[-1]

    @staticmethod
    def _header_value(block: str, name: str) -> str | None:
        name_l = name.lower()
        for line in block.splitlines():
            if ":" not in line:
                continue
            key, _sep, value = line.partition(":")
            if key.strip().lower() == name_l:
                return value.strip()
        return None

    @staticmethod
    def _parse_content_range(value: str) -> tuple[int, int, int | None]:
        match = _CONTENT_RANGE_RE.match(value.strip())
        if match is None:
            raise CurlTransferError(
                f"unparseable Content-Range {value!r}; "
                "refusing to append to staged file"
            )
        start = int(match.group(1))
        end = int(match.group(2))
        total_s = match.group(3)
        total = None if total_s == "*" else int(total_s)
        return start, end, total

    @classmethod
    def _validate_partial_content(
        cls,
        *,
        dump_path: Path,
        offset: int,
        body_path: Path,
    ) -> None:
        """Ensure final 206 ``Content-Range`` matches offset, body, and object end.

        Rejects without appending when metadata is missing, wrong-offset,
        inconsistent with the received body length, or does not reach the
        end of the object.
        """
        block = cls._read_final_header_block(dump_path)
        content_range = cls._header_value(block, "Content-Range")
        if content_range is None:
            raise CurlTransferError(
                "HTTP 206 missing Content-Range; "
                "refusing to append to staged file"
            )

        start, end, total = cls._parse_content_range(content_range)
        body_len = body_path.stat().st_size if body_path.is_file() else 0

        if start != offset:
            raise CurlTransferError(
                f"Content-Range start {start} != requested offset {offset}; "
                "refusing to append to staged file"
            )
        if end < start:
            raise CurlTransferError(
                f"Content-Range end {end} < start {start}; "
                "refusing to append to staged file"
            )
        span = end - start + 1
        if span != body_len:
            raise CurlTransferError(
                f"Content-Range span {span} != received body length {body_len}; "
                "refusing to append to staged file"
            )
        if total is None:
            raise CurlTransferError(
                "Content-Range total is unknown (*); "
                "refusing to append to staged file"
            )
        if end + 1 != total:
            raise CurlTransferError(
                f"Content-Range end {end} does not reach object size {total}; "
                "refusing to append to staged file"
            )

    @staticmethod
    def _append_chunk(staged: Path, chunk_path: Path) -> None:
        with staged.open("ab") as out_f, chunk_path.open("rb") as in_f:
            shutil.copyfileobj(in_f, out_f)

    @staticmethod
    def _finalize(staged: Path, destination: Path) -> None:
        if not staged.is_file():
            raise CurlTransferError(f"missing staged file after transfer: {staged}")
        staged.replace(destination)

    @staticmethod
    def _unlink_if_exists(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.debug("could not remove temporary path %s", path, exc_info=True)

    def _worker_command(
        self,
        *,
        url: str,
        destination: Path,
        expected_size: int | None,
    ) -> list[str]:
        argv = [
            sys.executable,
            "-m",
            "hf_pull.infrastructure.large_file_transfer",
            "--url",
            url,
            "--destination",
            str(destination),
        ]
        if expected_size is not None:
            argv.extend(["--expected-size", str(int(expected_size))])
        if self._curl_path:
            argv.extend(["--curl-path", self._curl_path])
        return argv

    def start(
        self,
        *,
        url: str,
        destination: Path,
        expected_size: int | None = None,
        token: str | None = None,
    ) -> LargeFileTransferHandle:
        """Start one isolated curl transfer worker and return its handle.

        Fails fast with :class:`CurlUnavailableError` when curl is missing,
        so no worker is started. The completed file is left at
        ``destination``.
        """
        self._resolve_curl()
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)

        child_env = os.environ.copy()
        auth_token = token if token is not None else self._token
        if auth_token:
            child_env["HF_TOKEN"] = auth_token

        stderr_file = tempfile.TemporaryFile()
        process = subprocess.Popen(
            self._worker_command(
                url=url, destination=destination, expected_size=expected_size
            ),
            env=child_env,
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
            start_new_session=True,
        )
        logger.info(
            "large_file_transfer worker started path=%s pid=%s destination=%s",
            TRANSFER_PATH,
            process.pid,
            destination,
        )
        return LargeFileTransferHandle(
            _process=process,
            destination=destination,
            _stderr_file=stderr_file,
        )


@dataclass
class LargeFileTransferHandle:
    """Exit/termination handle for one isolated curl transfer worker."""

    _process: subprocess.Popen[bytes]
    destination: Path
    _stderr_file: IO[bytes] | None = field(default=None, repr=False)

    @property
    def staged_path(self) -> Path:
        """The curl staged file (``destination`` + ``.part``)."""
        return LargeFileTransfer.staged_path(self.destination)

    def progress_size(self) -> int:
        """Bytes received so far in this attempt's files.

        A resume writes the range body to a chunk file, then appends it to
        the staged file. Counting both keeps the total growing through the
        append, so the hang watch does not see a stall there.
        """
        staged = self.staged_path
        total = _size_or_zero(staged)
        for chunk in range_temp_paths(staged):
            if chunk.name.endswith(_CHUNK_SUFFIX):
                total += _size_or_zero(chunk)
        if total == 0:
            total = _size_or_zero(self.destination)
        return total

    @property
    def pid(self) -> int | None:
        return self._process.pid

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    def poll(self) -> int | None:
        return self._process.poll()

    def wait(self, timeout: float | None = None) -> int:
        return self._process.wait(timeout=timeout)

    def terminate(self) -> None:
        """Stop the worker and curl (SIGTERM to the whole process group).

        Signalling the group stops curl even if the worker is slow to run
        its handler; the worker still removes its temp files on the way out.
        """
        if self._process.poll() is not None:
            return
        try:
            os.killpg(self._process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            self._process.terminate()

    def kill(self) -> None:
        """Force-kill the worker and curl (the whole process group)."""
        if self._process.poll() is not None:
            return
        try:
            os.killpg(self._process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            self._process.kill()

    def stderr_text(self) -> str:
        if self._stderr_file is None:
            return ""
        try:
            self._stderr_file.flush()
            self._stderr_file.seek(0)
            return self._stderr_file.read().decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return ""


def _exit_on_sigterm(signum: int, _frame: object) -> None:
    # SystemExit unwinds subprocess.run (which kills curl) and the
    # finally blocks that delete the token config and range chunk.
    raise SystemExit(128 + signum)


def worker_main(argv: Sequence[str] | None = None) -> int:
    """CLI entry for the isolated curl transfer worker process."""
    parser = argparse.ArgumentParser(
        prog="hf_pull.infrastructure.large_file_transfer",
        description="Download one oversized Hub file with curl range requests",
    )
    parser.add_argument("--url", required=True)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--expected-size", type=int, default=None)
    parser.add_argument("--curl-path", default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)

    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        LargeFileTransfer(curl_path=args.curl_path).transfer(
            url=args.url,
            destination=args.destination,
            expected_size=args.expected_size,
        )
    except Exception as exc:  # noqa: BLE001 — worker must map all failures to exit status
        print(f"large file transfer failed: {exc}", file=sys.stderr)
        return 1
    return 0


def main() -> None:
    raise SystemExit(worker_main())


if __name__ == "__main__":
    main()
