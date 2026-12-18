"""HttpTransfer: Xet-disabled Hub HTTP download for sub-threshold files."""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Sequence

# Hub reads this at import time; the worker process must set it before import.
ENV_DISABLE_XET = "HF_HUB_DISABLE_XET"

# Full Git SHA-1 only — branches/tags/short SHAs are mutable or ambiguous.
_IMMUTABLE_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def require_immutable_commit(revision: str | None) -> str:
    """Return a full commit SHA, or raise if omitted or mutable.

    Inventory pins a commit before transfer. Accepting ``main`` (or any other
    branch/tag) here can stage bytes from a different commit than the one
    inventoried if the ref advances between those steps.
    """
    if revision is None:
        raise ValueError(
            "revision is required: pass a resolved immutable commit SHA "
            "(40 hex characters), not a branch or tag"
        )
    text = str(revision).strip().lower()
    if not text:
        raise ValueError(
            "revision is required: pass a resolved immutable commit SHA "
            "(40 hex characters), not a branch or tag"
        )
    if not _IMMUTABLE_COMMIT_RE.fullmatch(text):
        raise ValueError(
            f"revision must be a resolved immutable commit SHA "
            f"(40 hex characters), got {revision!r}"
        )
    return text


def incomplete_artifact_prefix(remote_path: str) -> str:
    """Return the Hub cache prefix for ``remote_path`` incomplete artifacts.

    ``huggingface_hub`` names local-dir incompletes as
    ``{short_hash(basename.metadata)}.{etag}.incomplete`` under the remote
    parent directory in ``.cache/huggingface/download/``.
    """
    metadata_name = f"{Path(remote_path).name}.metadata"
    digest = hashlib.sha1(metadata_name.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode()


class HttpTransferError(RuntimeError):
    """Raised when an isolated HTTP transfer worker fails."""


def local_dir_for(destination: Path, remote_path: str) -> Path:
    """Return ``local_dir`` such that ``local_dir / remote_path`` is the final file.

    ``destination`` may be the final path (``.../remote_path``) or the
    orchestrator's staged sibling (``.../remote_path.part``). Raises
    ``ValueError`` when ``destination`` does not align with ``remote_path``.
    """
    destination = Path(destination)
    remote = Path(remote_path)
    if remote.is_absolute() or ".." in remote.parts:
        raise ValueError(f"remote_path must be a relative Hub file path, got {remote_path!r}")
    if not remote.parts:
        raise ValueError("remote_path must not be empty")

    # run_model_download stages as ``<final_name>.part`` beside the final path.
    aligned = destination
    if destination.suffix == ".part" and destination.stem == remote.name:
        aligned = destination.with_name(destination.stem)

    n = len(remote.parts)
    if len(aligned.parts) < n or aligned.parts[-n:] != remote.parts:
        raise ValueError(
            f"destination {destination} does not end with remote_path {remote_path!r}"
        )

    local_dir = aligned
    for _ in remote.parts:
        local_dir = local_dir.parent
    return local_dir


def resolve_staged_artifact(
    *,
    local_dir: Path,
    remote_path: str,
    destination: Path,
) -> Path:
    """Return the growing incomplete artifact when present, else ``destination``.

    With ``hf_hub_download(..., local_dir=...)``, HTTP progress is written under
    ``<local_dir>/.cache/huggingface/download/`` as ``*.incomplete`` files.
    """
    local_dir = Path(local_dir)
    destination = Path(destination)
    remote = Path(remote_path)

    cache_download = local_dir / ".cache" / "huggingface" / "download"
    search_dir = cache_download / remote.parent if remote.parent != Path(".") else cache_download
    if search_dir.is_dir():
        # Match only this remote file's prefix — never a sibling leftover.
        prefix = incomplete_artifact_prefix(remote_path)
        incompletes = [
            p for p in search_dir.glob(f"{prefix}.*.incomplete") if p.is_file()
        ]
        if incompletes:
            return max(incompletes, key=lambda p: p.stat().st_mtime_ns)

    sibling = Path(str(destination) + ".incomplete")
    if sibling.is_file():
        return sibling
    return destination


def download_one_file(
    *,
    repo_id: str,
    remote_path: str,
    destination: Path,
    revision: str,
) -> Path:
    """Download one revision-pinned file via the official Hub client.

    Must only run in a worker whose environment already has
    ``HF_HUB_DISABLE_XET=1`` before this function imports ``huggingface_hub``.
    Leaves the completed bytes at ``destination``; does not publish beyond that
    staged path. ``revision`` must be a full immutable commit SHA.
    """
    pinned = require_immutable_commit(revision)

    if os.environ.get(ENV_DISABLE_XET) != "1":
        raise RuntimeError(
            f"{ENV_DISABLE_XET}=1 must be set before importing huggingface_hub"
        )

    # Import only after the Xet-disable flag is confirmed in this process.
    from huggingface_hub import hf_hub_download

    destination = Path(destination)
    local_dir = local_dir_for(destination, remote_path)
    local_dir.mkdir(parents=True, exist_ok=True)

    downloaded = hf_hub_download(
        repo_id=repo_id,
        filename=remote_path,
        revision=pinned,
        local_dir=str(local_dir),
    )
    downloaded_path = Path(downloaded)
    if downloaded_path.resolve() != destination.expanduser().resolve():
        destination.parent.mkdir(parents=True, exist_ok=True)
        downloaded_path.replace(destination)
    return destination


@dataclass
class HttpTransferHandle:
    """Exit/termination handle for one isolated HTTP transfer worker."""

    _process: subprocess.Popen[bytes]
    destination: Path
    local_dir: Path
    remote_path: str
    # Captures worker stderr without a pipe buffer; see ``HttpTransfer.start``.
    _stderr_file: IO[bytes] | None = field(default=None, repr=False)

    @property
    def staged_path(self) -> Path:
        """Path of the actual growing staged artifact for hang/progress watches."""
        return resolve_staged_artifact(
            local_dir=self.local_dir,
            remote_path=self.remote_path,
            destination=self.destination,
        )

    @property
    def pid(self) -> int | None:
        return self._process.pid

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    def poll(self) -> int | None:
        """Return the worker exit code if finished, else ``None``."""
        return self._process.poll()

    def wait(self, timeout: float | None = None) -> int:
        """Block until the worker exits; return its exit code."""
        return self._process.wait(timeout=timeout)

    def terminate(self) -> None:
        """Request graceful termination of the worker process."""
        if self._process.poll() is None:
            self._process.terminate()

    def kill(self) -> None:
        """Force-kill the worker process."""
        if self._process.poll() is None:
            self._process.kill()

    def stderr_text(self) -> str:
        """Return captured worker stderr (safe after the process has exited)."""
        if self._stderr_file is None:
            return ""
        try:
            self._stderr_file.flush()
            self._stderr_file.seek(0)
            return self._stderr_file.read().decode("utf-8", errors="replace")
        except (OSError, ValueError):
            return ""


def worker_main(argv: Sequence[str] | None = None) -> int:
    """CLI entry for the isolated HTTP transfer worker process."""
    parser = argparse.ArgumentParser(
        prog="hf_pull.infrastructure.http_transfer",
        description="Download one Hub file with HF_HUB_DISABLE_XET=1",
    )
    parser.add_argument("--repo-id", required=True)
    parser.add_argument("--remote-path", required=True)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument(
        "--revision",
        required=True,
        help="resolved immutable commit SHA (40 hex characters)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        pinned = require_immutable_commit(args.revision)
    except ValueError as exc:
        print(f"http transfer failed: {exc}", file=sys.stderr)
        return 1

    if os.environ.get(ENV_DISABLE_XET) != "1":
        print(
            f"{ENV_DISABLE_XET}=1 must be set before importing huggingface_hub",
            file=sys.stderr,
        )
        return 2

    try:
        download_one_file(
            repo_id=args.repo_id,
            remote_path=args.remote_path,
            destination=args.destination,
            revision=pinned,
        )
    except Exception as exc:  # noqa: BLE001 — worker must map all failures to exit status
        print(f"http transfer failed: {exc}", file=sys.stderr)
        return 1
    return 0


class HttpTransfer:
    """Transfer one sub-threshold file through the official Hugging Face Hub
    client in an isolated operation with HF_HUB_DISABLE_XET=1.
    """

    def _worker_command(
        self,
        *,
        repo_id: str,
        remote_path: str,
        destination: Path,
        revision: str,
    ) -> list[str]:
        pinned = require_immutable_commit(revision)
        return [
            sys.executable,
            "-m",
            "hf_pull.infrastructure.http_transfer",
            "--repo-id",
            repo_id,
            "--remote-path",
            remote_path,
            "--destination",
            str(destination),
            "--revision",
            pinned,
        ]

    def _child_env(self, *, token: str | None) -> dict[str, str]:
        """Build worker env without mutating the parent/daemon process environ."""
        child_env = os.environ.copy()
        child_env[ENV_DISABLE_XET] = "1"
        # Keep the HTTP writer sequential; hang detection expects steady growth.
        child_env.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "0")
        child_env.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        if token:
            child_env["HF_TOKEN"] = token
        return child_env

    def start(
        self,
        *,
        repo_id: str,
        remote_path: str,
        destination: Path,
        revision: str,
        token: str | None = None,
    ) -> HttpTransferHandle:
        """Start one isolated worker for a commit-pinned Hub file.

        ``revision`` must be a resolved immutable commit SHA (40 hex). Does not
        modify the parent process environment. The completed file is left at
        ``destination`` (staged); this adapter does not publish it into the
        verified model library layout.
        """
        pinned = require_immutable_commit(revision)
        destination = Path(destination)
        local_dir = local_dir_for(destination, remote_path)
        local_dir.mkdir(parents=True, exist_ok=True)

        # Avoid PIPE for stdout/stderr: Hub progress or logging can fill the OS
        # pipe buffer, block the worker on its next write, and look like a hang
        # to poll/wait callers that never drain. DEVNULL absorbs stdout; a
        # TemporaryFile captures stderr for failure diagnostics without a cap.
        stderr_file = tempfile.TemporaryFile()
        process = subprocess.Popen(
            self._worker_command(
                repo_id=repo_id,
                remote_path=remote_path,
                destination=destination,
                revision=pinned,
            ),
            env=self._child_env(token=token),
            stdout=subprocess.DEVNULL,
            stderr=stderr_file,
        )
        return HttpTransferHandle(
            _process=process,
            destination=destination,
            local_dir=local_dir,
            remote_path=remote_path,
            _stderr_file=stderr_file,
        )

    def transfer(
        self,
        *,
        repo_id: str,
        remote_path: str,
        destination: Path,
        revision: str,
        token: str | None = None,
    ) -> None:
        """Download one file via the Hub client with Xet disabled (blocking)."""
        pinned = require_immutable_commit(revision)
        handle = self.start(
            repo_id=repo_id,
            remote_path=remote_path,
            destination=Path(destination),
            revision=pinned,
            token=token,
        )
        returncode = handle.wait()
        if returncode != 0:
            stderr = handle.stderr_text().strip()
            detail = f": {stderr}" if stderr else ""
            raise HttpTransferError(
                f"HTTP transfer failed for {repo_id}@{pinned}:{remote_path} "
                f"(exit {returncode}){detail}"
            )


def main() -> None:
    raise SystemExit(worker_main())


if __name__ == "__main__":
    main()
