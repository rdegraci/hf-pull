"""DownloadStore: persistent model library folders under download.dest_dir."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Mapping, Sequence

from hf_pull.domain.model_repo import FileOutcome, ModelRepo
from hf_pull.domain.repo_file import RepoFile

_LIBRARY_FILENAME = ".hf_pull_library.json"
_RECORD_FILENAME = ".hf_pull_record.json"
SHA256SUMS_FILENAME = ".hf_pull_sha256sums.txt"
_VERIFY_FILENAME = ".hf_pull_verify.json"
# Staged downloads live under this reserved directory so a Hub file whose
# final name ends in ``.part`` (or any other suffix) can never collide with
# another file's staging path.
_STAGING_DIRNAME = ".hf_pull_staging"
_META_NAMES = frozenset(
    {_LIBRARY_FILENAME, _RECORD_FILENAME, SHA256SUMS_FILENAME, _VERIFY_FILENAME}
)
_RESERVED_PATH_PARTS = frozenset({*_META_NAMES, _STAGING_DIRNAME})


class PathEscapeError(ValueError):
    """Raised when a relative path escapes the model folder or uses a symlink."""


class DownloadFolderUnavailableError(OSError):
    """Raised when the download folder sits on a drive that is not mounted."""

    def __init__(self, folder: Path, volume: Path) -> None:
        super().__init__(
            f"Download folder not available: {volume} is not mounted. "
            f"Reconnect the drive that holds {folder}."
        )
        self.folder = folder
        self.volume = volume


def unmounted_volume(path: Path | str) -> Path | None:
    """Return ``/Volumes/<name>`` when ``path`` lives there and it is not mounted.

    macOS can leave an empty ``/Volumes/<name>`` folder behind after a network
    drive drops; creating folders inside it would write to the internal disk.
    """
    parts = Path(path).parts
    if len(parts) >= 3 and parts[0] == "/" and parts[1] == "Volumes":
        volume = Path("/", "Volumes", parts[2])
        if not os.path.ismount(volume):
            return volume
    return None


def require_mounted(path: Path | str) -> None:
    """Raise DownloadFolderUnavailableError when ``path`` is on a missing drive."""
    volume = unmounted_volume(path)
    if volume is not None:
        raise DownloadFolderUnavailableError(Path(path), volume)


class DownloadStore:
    """Manage persistent model library records and per-model folders under the
    operator-selected download.dest_dir, defaulting to <appdir>/downloads when
    unset or empty. Inspect local file presence and byte sizes, detect incomplete
    artifacts, report on-disk usage, and remove model folders on command.
    """

    def __init__(self, dest_dir: Path | str) -> None:
        self.dest_dir = Path(dest_dir).expanduser().resolve()
        require_mounted(self.dest_dir)
        self.dest_dir.mkdir(parents=True, exist_ok=True)

    def _library_path(self) -> Path:
        return self.dest_dir / _LIBRARY_FILENAME

    def _record_path(self, repo_id: str) -> Path:
        return self.model_dir(repo_id) / _RECORD_FILENAME

    def _load_library(self) -> list[str]:
        path = self._library_path()
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if isinstance(item, str) and item.strip()]

    def _save_library(self, repo_ids: list[str]) -> None:
        self._atomic_write_json(self._library_path(), repo_ids)

    @staticmethod
    def _atomic_write_json(path: Path, payload: Any) -> None:
        require_mounted(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        text = json.dumps(payload, indent=2, sort_keys=False) + "\n"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    @staticmethod
    def _normalize_repo_id(repo_id: str) -> str:
        text = str(repo_id).strip()
        if not text:
            raise ValueError("repo_id must be a non-empty string")
        return text

    @staticmethod
    def _is_under(root: Path, candidate: Path) -> bool:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            return False

    def _assert_model_dir_safe(self, model_root: Path) -> Path:
        """Ensure the model folder stays under dest_dir and is not a symlink escape."""
        dest = self.dest_dir.resolve()
        if model_root.exists() or model_root.is_symlink():
            if model_root.is_symlink():
                raise PathEscapeError(
                    f"refusing symlink model folder: {model_root}"
                )
            resolved = model_root.resolve()
        else:
            resolved = model_root.expanduser().resolve(strict=False)
        if not self._is_under(dest, resolved):
            raise PathEscapeError(
                f"model folder escapes download root: {model_root}"
            )
        return resolved

    def _safe_relative_path(self, model_root: Path, relative_path: str) -> Path:
        """Resolve a repo-relative path under ``model_root`` without escapes."""
        text = str(relative_path)
        if not text or text.strip() != text:
            raise PathEscapeError(
                f"relative path must be a non-empty, unpadded string, "
                f"got {relative_path!r}"
            )
        rel = Path(text)
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            raise PathEscapeError(
                f"relative path must stay inside the model folder, "
                f"got {relative_path!r}"
            )
        if any(part in _RESERVED_PATH_PARTS for part in rel.parts):
            raise PathEscapeError(
                f"relative path must not target store metadata or staging, "
                f"got {relative_path!r}"
            )

        root = self._assert_model_dir_safe(model_root)
        # Walk each segment so intermediate symlinks cannot escape.
        current = root
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                try:
                    target = current.resolve()
                except OSError as exc:
                    raise PathEscapeError(
                        f"cannot resolve symlink at {current}: {exc}"
                    ) from exc
                if not self._is_under(root, target):
                    raise PathEscapeError(
                        f"symlink escapes model folder: {relative_path!r}"
                    )
        try:
            resolved = current.resolve(strict=False)
        except OSError as exc:
            raise PathEscapeError(
                f"cannot resolve path {relative_path!r}: {exc}"
            ) from exc
        if not self._is_under(root, resolved):
            raise PathEscapeError(
                f"relative path escapes model folder: {relative_path!r}"
            )
        return current

    def staged_path_for(self, repo_id: str, relative_path: str) -> Path:
        """Return the staging path for ``relative_path`` under the model folder.

        Staging uses a reserved ``.hf_pull_staging/`` tree that mirrors the
        repository-relative layout. That namespace cannot overlap any accepted
        final path (including names that end in ``.part``).
        """
        model_root = self.model_dir(repo_id)
        # Validate the relative path the same way final inspection does.
        self._safe_relative_path(model_root, relative_path)
        return self._staged_path(model_root, relative_path)

    def _staged_path(self, model_root: Path, relative_path: str) -> Path:
        """Map a validated repo-relative path to its staging location."""
        rel = Path(relative_path)
        return (model_root / _STAGING_DIRNAME).joinpath(*rel.parts)

    def _repo_file_to_dict(self, entry: RepoFile) -> dict[str, Any]:
        return {
            "path": entry.path,
            "expected_size": int(entry.expected_size),
            "digest": entry.digest,
            "resolve_url": entry.resolve_url,
            "revision": entry.revision,
        }

    def _repo_file_from_mapping(self, data: Mapping[str, Any]) -> RepoFile:
        path = str(data.get("path", "")).strip()
        if not path:
            raise ValueError("inventory entry path must be a non-empty string")
        return RepoFile(
            path=path,
            expected_size=int(data["expected_size"]),
            digest=data.get("digest"),
            resolve_url=data.get("resolve_url"),
            revision=data.get("revision"),
        )

    def _load_record(self, repo_id: str) -> ModelRepo:
        normalized = self._normalize_repo_id(repo_id)
        local_dir = self.model_dir(normalized)
        record_path = self._record_path(normalized)
        inventory: tuple[RepoFile, ...] = ()
        outcomes: dict[str, FileOutcome] = {}
        include: tuple[str, ...] = ()
        if record_path.is_file() and not record_path.is_symlink():
            try:
                raw = json.loads(record_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raw = None
            if isinstance(raw, dict):
                inv_raw = raw.get("inventory", [])
                if isinstance(inv_raw, list):
                    parsed: list[RepoFile] = []
                    for item in inv_raw:
                        if isinstance(item, Mapping):
                            try:
                                parsed.append(self._repo_file_from_mapping(item))
                            except (KeyError, TypeError, ValueError):
                                continue
                    inventory = tuple(parsed)
                out_raw = raw.get("file_outcomes", {})
                if isinstance(out_raw, Mapping):
                    for key, value in out_raw.items():
                        if not isinstance(value, Mapping):
                            continue
                        try:
                            outcome = FileOutcome.from_mapping(
                                {**dict(value), "path": value.get("path", key)}
                            )
                        except (TypeError, ValueError):
                            continue
                        outcomes[outcome.path] = outcome
                inc_raw = raw.get("include", [])
                if isinstance(inc_raw, list):
                    include = tuple(
                        str(item) for item in inc_raw if isinstance(item, str) and item
                    )
        return ModelRepo(
            repo_id=normalized,
            local_dir=local_dir,
            inventory=inventory,
            file_outcomes=outcomes,
            include=include,
        )

    def _record_payload(self, repo: ModelRepo) -> dict[str, Any]:
        return {
            "repo_id": repo.repo_id,
            "include": list(repo.include),
            "inventory": [self._repo_file_to_dict(item) for item in repo.inventory],
            "file_outcomes": {
                path: outcome.to_dict()
                for path, outcome in sorted(repo.file_outcomes.items())
            },
        }

    def list_repo_ids(self) -> list[str]:
        """Return durable library repo IDs in registration order."""
        return list(self._load_library())

    def has_model(self, repo_id: str) -> bool:
        """Return True when the library has a durable row for repo_id."""
        return self._normalize_repo_id(repo_id) in self._load_library()

    def get_model(self, repo_id: str) -> ModelRepo:
        """Reopen a durable model record (inventory + outcomes + folder)."""
        normalized = self._normalize_repo_id(repo_id)
        if normalized not in self._load_library():
            raise KeyError(f"No library row for {normalized!r}")
        return self._load_record(normalized)

    def ensure_model(self, repo_id: str) -> ModelRepo:
        """Persist a library row and model folder; idempotent for existing rows."""
        normalized = self._normalize_repo_id(repo_id)
        ids = self._load_library()
        if normalized not in ids:
            ids.append(normalized)
            self._save_library(ids)
        local_dir = self.model_dir(normalized)
        self._assert_model_dir_safe(local_dir)
        require_mounted(local_dir)
        local_dir.mkdir(parents=True, exist_ok=True)
        repo = self._load_record(normalized)
        if not self._record_path(normalized).is_file():
            self.save_model_record(repo)
        return self._load_record(normalized)

    def save_model_record(self, repo: ModelRepo) -> ModelRepo:
        """Atomically persist inventory and per-file outcomes for ``repo``."""
        normalized = self._normalize_repo_id(repo.repo_id)
        if normalized not in self._load_library():
            raise KeyError(f"No library row for {normalized!r}")
        local_dir = self.model_dir(normalized)
        self._assert_model_dir_safe(local_dir)
        require_mounted(local_dir)
        local_dir.mkdir(parents=True, exist_ok=True)
        payload = self._record_payload(
            ModelRepo(
                repo_id=normalized,
                local_dir=local_dir,
                inventory=tuple(repo.inventory),
                file_outcomes=dict(repo.file_outcomes),
                include=tuple(repo.include),
            )
        )
        self._atomic_write_json(self._record_path(normalized), payload)
        return self._load_record(normalized)

    def update_include(self, repo_id: str, include: Sequence[str]) -> ModelRepo:
        """Atomically replace the include patterns for ``repo_id``."""
        repo = self.get_model(repo_id)
        return self.save_model_record(repo.with_include(include))

    def update_inventory(
        self, repo_id: str, inventory: Sequence[RepoFile]
    ) -> ModelRepo:
        """Atomically replace the last Hub inventory for ``repo_id``."""
        repo = self.get_model(repo_id)
        return self.save_model_record(repo.with_inventory(inventory))

    def update_file_outcome(
        self, repo_id: str, outcome: FileOutcome
    ) -> ModelRepo:
        """Atomically upsert one per-file outcome for ``repo_id``."""
        repo = self.get_model(repo_id)
        return self.save_model_record(repo.with_file_outcome(outcome))

    def model_dir(self, repo_id: str) -> Path:
        """Return the local folder path for a model repository."""
        normalized = self._normalize_repo_id(repo_id)
        # Join segments without resolving so callers see the intended layout.
        return self.dest_dir.joinpath(*normalized.split("/"))

    def local_size(self, repo_id: str) -> int:
        """Return total on-disk bytes for a model folder (final + staged).

        Metadata files and symlink escapes are excluded. Staged bytes under
        ``.hf_pull_staging/`` are included so partial downloads contribute to
        on-disk usage.
        """
        return self.local_usage(repo_id)[0]

    def local_usage(self, repo_id: str) -> tuple[int, int]:
        """Return ``(bytes, file_count)`` for a model folder; see local_size."""
        root = self.model_dir(repo_id)
        if not root.is_dir() or root.is_symlink():
            return 0, 0
        try:
            root_resolved = self._assert_model_dir_safe(root)
        except PathEscapeError:
            return 0, 0

        total = 0
        count = 0
        for dirpath, dirnames, filenames in os.walk(
            root, topdown=True, followlinks=False
        ):
            current = Path(dirpath)
            # Do not descend through directory symlinks.
            dirnames[:] = [
                name
                for name in dirnames
                if not (current / name).is_symlink()
            ]
            for name in filenames:
                if name in _META_NAMES:
                    continue
                path = current / name
                if path.is_symlink():
                    try:
                        target = path.resolve()
                    except OSError:
                        continue
                    if not self._is_under(root_resolved, target):
                        continue
                try:
                    if path.is_file():
                        total += path.stat().st_size
                        count += 1
                except OSError:
                    continue
        return total, count

    def load_verify_record(self, repo_id: str) -> dict[str, Any]:
        """Return the last Verify results for ``repo_id`` (empty when none)."""
        path = self.model_dir(repo_id) / _VERIFY_FILENAME
        if not path.is_file() or path.is_symlink():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def save_verify_record(self, repo_id: str, record: Mapping[str, Any]) -> None:
        """Atomically persist Verify results beside the model files."""
        root = self.model_dir(repo_id)
        self._assert_model_dir_safe(root)
        self._atomic_write_json(root / _VERIFY_FILENAME, dict(record))

    def write_sha256sums(
        self, repo_id: str, entries: Sequence[tuple[str, str]]
    ) -> Path:
        """Write ``sha256sum``-format lines (``<hex>  <path>``) for the model.

        The file sits in the model folder so ``shasum -a 256 -c`` can be run
        from there without hf-pull.
        """
        root = self.model_dir(repo_id)
        self._assert_model_dir_safe(root)
        require_mounted(root)
        root.mkdir(parents=True, exist_ok=True)
        path = root / SHA256SUMS_FILENAME
        tmp = path.with_suffix(path.suffix + ".tmp")
        text = "".join(f"{hex_digest}  {rel}\n" for hex_digest, rel in entries)
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        return path

    def inspect_file(self, repo_id: str, relative_path: str) -> dict[str, Any]:
        """Return presence and byte size for one repository-relative path.

        Final files and staged copies under ``.hf_pull_staging/`` are
        distinct namespaces: a staged partial without a final file is
        reported as incomplete. A Hub file named ``weights.part`` never
        collides with staging for ``weights``. Path traversal and symlink
        escapes are rejected.
        """
        model_root = self.model_dir(repo_id)
        final = self._safe_relative_path(model_root, relative_path)
        staged = self._staged_path(model_root, relative_path)
        root = self._assert_model_dir_safe(model_root)

        present = False
        if final.is_symlink():
            try:
                target = final.resolve()
            except OSError as exc:
                raise PathEscapeError(
                    f"cannot resolve final path for {relative_path!r}: {exc}"
                ) from exc
            if not self._is_under(root, target):
                raise PathEscapeError(
                    f"final symlink escapes model folder: {relative_path!r}"
                )
            present = target.is_file()
        elif final.is_file():
            present = True

        staged_is_file = False
        if staged.is_symlink():
            try:
                staged_target = staged.resolve()
            except OSError as exc:
                raise PathEscapeError(
                    f"cannot resolve staged path for {relative_path!r}: {exc}"
                ) from exc
            if not self._is_under(root, staged_target):
                raise PathEscapeError(
                    f"staged symlink escapes model folder: {relative_path!r}"
                )
            staged_is_file = staged_target.is_file()
        elif staged.is_file():
            staged_is_file = True

        incomplete = (not present) and staged_is_file

        size = 0
        if present:
            try:
                size = final.stat().st_size
            except OSError:
                size = 0
        elif staged_is_file:
            try:
                size = staged.stat().st_size
            except OSError:
                size = 0
        return {
            "present": present,
            "size": size,
            "incomplete": incomplete,
            "incomplete_artifact": incomplete,
            "staged": bool(staged_is_file),
            "final_path": str(final),
            "staged_path": str(staged),
        }

    def remove_model(self, repo_id: str) -> None:
        """Remove the model folder and its library record.

        Neighboring model folders under the same download root are left
        untouched. Symlink model folders and paths that escape the download
        root are refused. The library row is dropped only after folder
        validation and deletion succeed (or the folder is already gone), so a
        refused or failed delete leaves the durable entry intact.
        """
        normalized = self._normalize_repo_id(repo_id)
        path = self.model_dir(normalized)
        if path.exists() or path.is_symlink():
            if path.is_symlink():
                raise PathEscapeError(
                    f"refusing to remove symlink model folder: {path}"
                )
            resolved = self._assert_model_dir_safe(path)
            # Never delete the download root itself.
            if resolved == self.dest_dir.resolve():
                raise PathEscapeError(
                    f"refusing to remove download root as a model folder: {path}"
                )
            shutil.rmtree(resolved)
        ids = [item for item in self._load_library() if item != normalized]
        self._save_library(ids)
