"""verify_model: hash every model file and compare with Hub digests."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from hf_pull.application import verify_results as vr
from hf_pull.application.progress_format import (  # noqa: F401 — re-exported
    ProgressLogTimer,
    format_bytes_pair,
    format_percent,
    progress_fields,
)
from hf_pull.application.create_model import default_transfer_claims
from hf_pull.application.inventory_repo import (
    inventory_repo as default_inventory_repo,
    model_inventory,
)
from hf_pull.application.transfer_claims import (
    ModelNotFoundError,
    TransferClaims,
)
from hf_pull.domain.repo_file import RepoFile
from hf_pull.domain.verification import (
    SHA256,
    DigestCancelledError,
    hash_file,
    parse_supported_digest,
)
from hf_pull.infrastructure.volume_info import is_network_path

_log = logging.getLogger("hf_pull.application.verify_model")

_DEFAULT_CHUNK_BYTES = 8 * 1024 * 1024
NETWORK_WORKERS = 1
LOCAL_WORKERS = 2


def progress_label(done: int, total: int) -> str:
    """Return ``verifying 1.234 % (6.298 GB / 510.311 GB)``."""
    return f"verifying {format_percent(done, total)} % ({format_bytes_pair(done, total)})"


@dataclass
class VerifyProgress:
    """Live progress for one running Verify (in-process only)."""

    repo_id: str
    total_bytes: int
    done_bytes: int = 0
    expected_sizes: dict[str, int] = field(default_factory=dict)
    file_bytes: dict[str, int] = field(default_factory=dict)
    finished: set[str] = field(default_factory=set)


_live_lock = threading.Lock()
_live: dict[str, VerifyProgress] = {}


def is_verify_active(repo_id: str) -> bool:
    with _live_lock:
        return repo_id in _live


def reset_verify_states() -> None:
    """Drop live Verify progress (tests / simulate process restart)."""
    with _live_lock:
        _live.clear()


VERIFY_STALL_SECONDS = 120.0
STALL_CHECK_SECONDS = 10.0


class StallWatch:
    """Warn once when a running Verify reads no bytes for ``stall_seconds``.

    A read from a dropped network drive can block for many minutes with no
    error; this makes that visible in the log. Logs again when bytes resume.
    """

    def __init__(
        self,
        progress: VerifyProgress,
        *,
        stall_seconds: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._progress = progress
        self._stall_seconds = (
            VERIFY_STALL_SECONDS if stall_seconds is None else float(stall_seconds)
        )
        self._monotonic = monotonic
        with _live_lock:
            self._last_bytes = progress.done_bytes
        self._last_change = monotonic()
        self._stalled = False

    def check(self) -> None:
        with _live_lock:
            done = self._progress.done_bytes
            reading = sorted(self._progress.file_bytes)
        now = self._monotonic()
        idle = now - self._last_change
        if done != self._last_bytes:
            if self._stalled:
                _log.warning(
                    "verify resumed repo=%s after %.0f s without progress",
                    self._progress.repo_id,
                    idle,
                )
            self._last_bytes = done
            self._last_change = now
            self._stalled = False
            return
        if not self._stalled and idle >= self._stall_seconds:
            self._stalled = True
            _log.warning(
                "verify stalled repo=%s file=%s no progress for %.0f s; "
                "the drive may be disconnected",
                self._progress.repo_id,
                ",".join(reading) or "-",
                idle,
            )

    def run(self, stop: threading.Event, interval: float | None = None) -> None:
        wait = STALL_CHECK_SECONDS if interval is None else float(interval)
        while not stop.wait(wait):
            self.check()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def verify_status(repo_id: str, *, store: Any) -> dict[str, Any]:
    """Return the row label and per-file labels for ``repo_id``.

    A live run reports ``verifying 1.234 % (6.298 GB / 510.311 GB)``; otherwise labels come from the
    saved record (``verified``, ``3 failed``, ``verify interrupted`` …).
    """
    with _live_lock:
        live = _live.get(repo_id)
        snapshot = None
        if live is not None:
            snapshot = (
                live.done_bytes,
                live.total_bytes,
                dict(live.expected_sizes),
                dict(live.file_bytes),
                set(live.finished),
            )
    record = vr.load_record(store, repo_id)
    files: dict[str, str] = {}
    saved_files = record.get("files") if isinstance(record.get("files"), Mapping) else {}
    for rel in saved_files:
        files[str(rel)] = vr.file_label(record, str(rel))
    if snapshot is None:
        return {"running": False, "label": vr.summary_label(record), "files": files}

    done, total, expected_sizes, file_bytes, finished = snapshot
    for rel, expected in expected_sizes.items():
        if rel in finished:
            continue
        if rel in file_bytes:
            files[rel] = progress_label(file_bytes[rel], expected)
        else:
            files[rel] = "waiting"
    return {"running": True, "label": progress_label(done, total), "files": files}


def _default_workers(model_dir: Path, detect_network: Callable[[Path], bool]) -> int:
    try:
        network = bool(detect_network(model_dir))
    except Exception:  # noqa: BLE001 — fall back to the safe choice
        network = True
    return NETWORK_WORKERS if network else LOCAL_WORKERS


def _previous_entry_reusable(
    previous: Mapping[str, Any] | None, expected: str | None, path: Path
) -> bool:
    if not isinstance(previous, Mapping):
        return False
    if previous.get("result") != vr.RESULT_VERIFIED:
        return False
    if previous.get("expected") != expected:
        return False
    return vr.stat_matches(path, previous)


def verify_model(
    repo_id: str,
    *,
    store: Any,
    claims: TransferClaims | None = None,
    inventory: Callable[..., list[Any]] | None = None,
    background: bool = True,
    workers: int | None = None,
    chunk_bytes: int = _DEFAULT_CHUNK_BYTES,
    detect_network: Callable[[Path], bool] = is_network_path,
    **kwargs: Any,
) -> dict[str, Any]:
    """Fetch Hub hashes, save them to ``.hf_pull_sha256sums.txt``, then hash
    every local file and compare.

    LFS files are checked against their Hub SHA-256; small Git files against
    their Git blob hash. Files that passed before and have the same size and
    mtime are skipped. Holds a verify claim for the whole run so Update,
    Delete, and a second Verify are refused; the claim's cancel event stops
    the run within one chunk read. Failed files are left in place and marked
    so the next Update downloads them again.
    """
    if store is None:
        raise TypeError("store is required")
    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")
    for key in ("run_download", "reconcile", "build_queue"):
        kwargs.pop(key, None)

    coordinator = claims if claims is not None else default_transfer_claims()
    inventory_fn = inventory if inventory is not None else default_inventory_repo

    coordinator.try_claim_verify(normalized)
    try:
        if not store.has_model(normalized):
            raise ModelNotFoundError(f"No library row for {normalized!r}")
        cancel_event = coordinator.cancel_event(normalized) or threading.Event()
        hub_files = [
            _as_repo_file(entry)
            for entry in model_inventory(inventory_fn, normalized, store=store, **kwargs)
        ]
        model_dir = Path(store.model_dir(normalized))

        sums = []
        for item in hub_files:
            parsed = parse_supported_digest(item.digest)
            if parsed is not None and parsed[0] == SHA256:
                sums.append((parsed[1], item.path))
        sums_path = store.write_sha256sums(normalized, sorted(sums, key=lambda e: e[1]))

        previous = vr.load_record(store, normalized)
        previous_files = previous.get("files") if isinstance(previous.get("files"), Mapping) else {}
        revision = next((f.revision for f in hub_files if f.revision), None)
        record: dict[str, Any] = {
            "state": vr.STATE_RUNNING,
            "revision": revision,
            "started_at": _now_iso(),
            "finished_at": None,
            "error": None,
            "files": {},
        }
        to_hash: list[RepoFile] = []
        skipped = 0
        for item in hub_files:
            path = model_dir / item.path
            prior = previous_files.get(item.path)
            if _previous_entry_reusable(prior, item.digest, path):
                record["files"][item.path] = dict(prior)
                skipped += 1
            else:
                record["files"][item.path] = {
                    "expected": item.digest,
                    "result": vr.RESULT_PENDING,
                    "size": None,
                    "mtime_ns": None,
                    "detail": None,
                    "checked_at": None,
                }
                to_hash.append(item)
        store.save_verify_record(normalized, record)

        total_bytes = sum(int(f.expected_size) for f in hub_files)
        progress = VerifyProgress(
            repo_id=normalized,
            total_bytes=total_bytes,
            done_bytes=total_bytes - sum(int(f.expected_size) for f in to_hash),
            expected_sizes={f.path: int(f.expected_size) for f in to_hash},
        )
        with _live_lock:
            _live[normalized] = progress
        worker_count = workers or _default_workers(model_dir, detect_network)
    except Exception:
        with _live_lock:
            _live.pop(normalized, None)
        coordinator.release(normalized)
        _log.exception("verify failed before hashing repo=%s", normalized)
        raise

    _log.info(
        "verify starting repo=%s files=%s to_hash=%s skipped_unchanged=%s "
        "bytes=%s workers=%s sums=%s",
        normalized,
        len(hub_files),
        len(to_hash),
        skipped,
        total_bytes,
        worker_count,
        sums_path,
    )

    def _run() -> None:
        started = time.monotonic()
        stop_watch = threading.Event()
        threading.Thread(
            target=StallWatch(progress).run,
            args=(stop_watch,),
            name=f"hf-pull-verify-stall:{normalized}",
            daemon=True,
        ).start()
        try:
            _hash_files(
                repo_id=normalized,
                store=store,
                model_dir=model_dir,
                record=record,
                to_hash=to_hash,
                progress=progress,
                cancel_event=cancel_event,
                workers=worker_count,
                chunk_bytes=chunk_bytes,
            )
            record["state"] = (
                vr.STATE_CANCELLED if cancel_event.is_set() else vr.STATE_DONE
            )
        except Exception as exc:  # noqa: BLE001 — record and log, never crash
            record["state"] = vr.STATE_ERROR
            record["error"] = str(exc)
            _log.exception("verify failed repo=%s", normalized)
        finally:
            stop_watch.set()
            record["finished_at"] = _now_iso()
            try:
                store.save_verify_record(normalized, record)
            except Exception:  # noqa: BLE001
                _log.exception("verify could not save results repo=%s", normalized)
            with _live_lock:
                _live.pop(normalized, None)
            coordinator.release(normalized)
            _log_totals(normalized, record, time.monotonic() - started)

    if background:
        thread = threading.Thread(
            target=_run, name=f"hf-pull-verify:{normalized}", daemon=True
        )
        try:
            thread.start()
        except Exception:
            with _live_lock:
                _live.pop(normalized, None)
            coordinator.release(normalized)
            raise
    else:
        _run()

    return {
        "repo_id": normalized,
        "files": len(hub_files),
        "to_hash": len(to_hash),
        "skipped": skipped,
        "sums_path": sums_path,
        "record": record,
    }


def _as_repo_file(entry: Any) -> RepoFile:
    if isinstance(entry, RepoFile):
        return entry
    return RepoFile(
        path=str(entry["path"]),
        expected_size=int(entry["expected_size"]),
        digest=entry.get("digest"),
        resolve_url=entry.get("resolve_url"),
        revision=entry.get("revision"),
    )


def _hash_files(
    *,
    repo_id: str,
    store: Any,
    model_dir: Path,
    record: dict[str, Any],
    to_hash: list[RepoFile],
    progress: VerifyProgress,
    cancel_event: threading.Event,
    workers: int,
    chunk_bytes: int,
) -> None:
    save_lock = threading.Lock()
    with _live_lock:
        timer = ProgressLogTimer(start_bytes=progress.done_bytes)

    def finish(item: RepoFile, entry: dict[str, Any], counted: int) -> None:
        with _live_lock:
            progress.done_bytes += max(0, int(item.expected_size) - counted)
            progress.finished.add(item.path)
            progress.file_bytes.pop(item.path, None)
        with save_lock:
            record["files"][item.path] = entry
            store.save_verify_record(repo_id, record)
        _log.info(
            "verify file repo=%s file=%s result=%s detail=%s",
            repo_id,
            item.path,
            entry["result"],
            entry.get("detail"),
        )

    def cancelled(item: RepoFile, entry: dict[str, Any], *, save: bool) -> None:
        # No bytes added: the row percent must not jump while cancelling.
        entry.update(result=vr.RESULT_UNCHECKED, detail="cancelled")
        with _live_lock:
            progress.finished.add(item.path)
            progress.file_bytes.pop(item.path, None)
        with save_lock:
            record["files"][item.path] = entry
            if save:
                store.save_verify_record(repo_id, record)

    def check(item: RepoFile) -> None:
        entry = dict(record["files"][item.path])
        entry["checked_at"] = _now_iso()
        if cancel_event.is_set():
            cancelled(item, entry, save=False)
            return
        path = model_dir / item.path
        try:
            info = path.stat()
        except FileNotFoundError:
            entry.update(result=vr.RESULT_MISSING, detail="file not found")
            finish(item, entry, 0)
            return
        except OSError as exc:
            entry.update(result=vr.RESULT_UNCHECKED, detail=f"read error: {exc}")
            finish(item, entry, 0)
            return
        entry.update(size=info.st_size, mtime_ns=info.st_mtime_ns)
        if info.st_size != int(item.expected_size):
            entry.update(
                result=vr.RESULT_FAILED,
                detail=f"size {info.st_size}, expected {item.expected_size}",
            )
            finish(item, entry, 0)
            return
        parsed = parse_supported_digest(item.digest)
        if parsed is None:
            entry.update(result=vr.RESULT_UNCHECKED, detail="Hub gave no hash")
            finish(item, entry, 0)
            return
        algorithm, expected_hex = parsed

        counted = 0

        def on_bytes(n: int) -> None:
            nonlocal counted
            counted += n
            with _live_lock:
                progress.done_bytes += n
                progress.file_bytes[item.path] = counted
                done, total = progress.done_bytes, progress.total_bytes
            rate = timer.due(done)
            if rate is not None:
                _log.info(
                    "verify progress repo=%s file=%s %s",
                    repo_id,
                    item.path,
                    progress_fields(done, total, rate),
                )

        with _live_lock:
            progress.file_bytes[item.path] = 0
        try:
            _, actual_hex = hash_file(
                path,
                algorithm,
                chunk_bytes=chunk_bytes,
                on_bytes=on_bytes,
                should_stop=cancel_event.is_set,
            )
        except DigestCancelledError:
            cancelled(item, entry, save=True)
            _log.info(
                "verify file repo=%s file=%s result=unchecked detail=cancelled",
                repo_id,
                item.path,
            )
            return
        except OSError as exc:
            entry.update(result=vr.RESULT_UNCHECKED, detail=f"read error: {exc}")
            finish(item, entry, counted)
            return
        if actual_hex == expected_hex:
            entry.update(result=vr.RESULT_VERIFIED, detail=None)
        else:
            entry.update(
                result=vr.RESULT_FAILED,
                detail=f"{algorithm} {actual_hex}, expected {expected_hex}",
            )
        finish(item, entry, counted)

    ordered = sorted(to_hash, key=lambda f: f.path)
    if workers <= 1:
        for item in ordered:
            check(item)
        return
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="hf-pull-hash") as pool:
        for future in [pool.submit(check, item) for item in ordered]:
            future.result()


def _log_totals(repo_id: str, record: Mapping[str, Any], elapsed: float) -> None:
    counts: dict[str, int] = {}
    for entry in record.get("files", {}).values():
        result = entry.get("result") if isinstance(entry, Mapping) else None
        counts[str(result)] = counts.get(str(result), 0) + 1
    _log.info(
        "verify finished repo=%s state=%s verified=%s failed=%s missing=%s "
        "unchecked=%s elapsed_s=%.1f",
        repo_id,
        record.get("state"),
        counts.get(vr.RESULT_VERIFIED, 0),
        counts.get(vr.RESULT_FAILED, 0),
        counts.get(vr.RESULT_MISSING, 0),
        counts.get(vr.RESULT_UNCHECKED, 0) + counts.get(vr.RESULT_PENDING, 0),
        elapsed,
    )
