"""HubClient: Hugging Face Hub inventory and URL resolution."""

from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Mapping
from urllib.parse import quote

logger = logging.getLogger(__name__)

# Default Hub origin when no endpoint override is provided.
_DEFAULT_ENDPOINT = "https://huggingface.co"


class InventoryError(ValueError):
    """Raised when Hub inventory cannot produce a complete, usable file list."""


def _sanitize_message(message: str, token: str | None) -> str:
    """Strip a bearer token from an error message when present."""
    if not token:
        return message
    return message.replace(token, "[REDACTED]")


def _is_folder(entry: Any) -> bool:
    """Return True for tree folder entries (skip; inventory is files only)."""
    entry_type = getattr(entry, "type", None)
    if entry_type in ("directory", "folder"):
        return True
    if type(entry).__name__ == "RepoFolder":
        return True
    if isinstance(entry, Mapping) and entry.get("type") in ("directory", "folder"):
        return True
    return False


def _entry_path(entry: Any) -> str:
    if isinstance(entry, Mapping):
        path = entry.get("path")
    else:
        path = getattr(entry, "path", None)
    if path is None or str(path).strip() == "":
        raise InventoryError("Hub tree entry is missing a repository-relative path")
    return str(path)


def _entry_size(entry: Any, path: str) -> int:
    if isinstance(entry, Mapping):
        if "size" not in entry:
            raise InventoryError(
                f"Hub inventory missing size for {path!r}; refusing to omit file"
            )
        size = entry["size"]
    else:
        if not hasattr(entry, "size"):
            raise InventoryError(
                f"Hub inventory missing size for {path!r}; refusing to omit file"
            )
        size = entry.size
    if size is None:
        raise InventoryError(
            f"Hub inventory missing size for {path!r}; refusing to omit file"
        )
    # bool is a subclass of int; float would be truncated by int() — reject both.
    if isinstance(size, bool) or isinstance(size, float):
        raise InventoryError(
            f"Hub inventory has non-integer size for {path!r}"
        )
    if isinstance(size, int):
        value = size
    else:
        try:
            value = int(size)
        except (TypeError, ValueError) as exc:
            raise InventoryError(
                f"Hub inventory has non-integer size for {path!r}"
            ) from exc
    if value < 0:
        raise InventoryError(f"Hub inventory has negative size for {path!r}")
    return value


def _is_hex(text: str, length: int) -> bool:
    return len(text) == length and all(c in "0123456789abcdef" for c in text)


def _entry_git_blob_digest(entry: Any) -> str | None:
    """Return ``gitsha1:<oid>`` for a plain (non-LFS) Git blob, else None.

    A Git blob OID is SHA-1 over ``b"blob <size>\\0" + content``, so it can be
    recomputed locally to check small files that have no LFS SHA-256.
    """
    if isinstance(entry, Mapping):
        oid = entry.get("blob_id") or entry.get("oid")
    else:
        oid = getattr(entry, "blob_id", None)
    if not oid:
        return None
    text = str(oid).strip().lower()
    if not _is_hex(text, 40):
        return None
    return f"gitsha1:{text}"


def _entry_digest(entry: Any) -> str | None:
    """Return a Verification-compatible digest when Hub provides a supported one.

    LFS entries expose content SHA-256 (``sha256:<hex>``). Plain Git files
    expose their blob OID, returned as ``gitsha1:<hex>``.
    """
    if isinstance(entry, Mapping):
        lfs = entry.get("lfs")
    else:
        lfs = getattr(entry, "lfs", None)
    if lfs is None:
        return _entry_git_blob_digest(entry)
    if isinstance(lfs, Mapping):
        sha256 = lfs.get("sha256") or lfs.get("oid")
    else:
        sha256 = getattr(lfs, "sha256", None)
    if not sha256:
        return None
    text = str(sha256).strip().lower()
    # SHA-256 is exactly 64 hex chars; truncated/padded values must be absent
    # so verification does not fail against a correctly downloaded file.
    if len(text) != 64 or any(c not in "0123456789abcdef" for c in text):
        return None
    return f"sha256:{text}"


def build_resolve_url(
    repo_id: str,
    path: str,
    *,
    revision: str,
    endpoint: str | None = None,
) -> str:
    """Build a revision-pinned Hub resolve URL without contacting the network."""
    base = (endpoint or _DEFAULT_ENDPOINT).rstrip("/")
    # Quote path segments but keep slashes for nested repository paths.
    quoted_path = quote(path.lstrip("/"), safe="/")
    quoted_revision = quote(revision, safe="")
    return f"{base}/{repo_id}/resolve/{quoted_revision}/{quoted_path}"


class HubClient:
    """List repository files and expected byte sizes, expose digests when available,
    and resolve Hub file URLs. Authenticate gated and private repositories using
    HF_TOKEN from the process environment or app-dir .env.
    """

    def __init__(
        self,
        *,
        token: str | None = None,
        revision: str = "main",
        endpoint: str | None = None,
        api: Any | None = None,
    ) -> None:
        """Configure Hub access.

        Parameters
        ----------
        token:
            HF bearer token. When omitted, ``HF_TOKEN`` from the process
            environment is used if set. Never logged or returned.
        revision:
            Default branch, tag, or commit when callers do not override.
        endpoint:
            Optional Hub API/web origin (tests / mirrors).
        api:
            Optional pre-built Hub API object (tests). When provided, token
            and endpoint are not used to construct a new client.
        """
        resolved_token = token
        if resolved_token is None:
            env = os.environ.get("HF_TOKEN")
            resolved_token = env.strip() if env else None
        elif isinstance(resolved_token, str):
            resolved_token = resolved_token.strip() or None

        self._token = resolved_token
        self._revision = revision
        self._endpoint = endpoint.rstrip("/") if endpoint else None
        self._api = api

    def __repr__(self) -> str:
        return (
            f"HubClient(revision={self._revision!r}, "
            f"endpoint={self._endpoint!r}, token_set={bool(self._token)})"
        )

    def _get_api(self) -> Any:
        if self._api is not None:
            return self._api
        from huggingface_hub import HfApi

        kwargs: dict[str, Any] = {"token": self._token}
        if self._endpoint is not None:
            kwargs["endpoint"] = self._endpoint
        return HfApi(**kwargs)

    def pin_revision(self, repo_id: str, revision: str | None = None) -> str:
        """Resolve a branch/tag/commit to a commit SHA for a consistent inventory."""
        rev = revision if revision is not None else self._revision
        api = self._get_api()
        try:
            # Prefer resolve_revision when it returns a concrete commit string.
            resolve = getattr(api, "resolve_revision", None)
            if callable(resolve):
                try:
                    resolved = resolve(
                        repo_id=repo_id,
                        repo_type="model",
                        revision=rev,
                        token=self._token,
                    )
                    sha = getattr(resolved, "resolved", None) or getattr(
                        resolved, "sha", None
                    )
                    if isinstance(sha, str) and sha.strip():
                        return sha.strip()
                except Exception:
                    # Fall through to repo_info for older clients / mocks.
                    pass

            info = api.repo_info(
                repo_id=repo_id,
                revision=rev,
                repo_type="model",
                token=self._token,
            )
            sha = getattr(info, "sha", None)
            if not isinstance(sha, str) or not sha.strip():
                raise InventoryError(
                    f"Hub did not return a commit SHA for {repo_id!r}@{rev!r}"
                )
            return sha.strip()
        except InventoryError:
            raise
        except Exception as exc:
            message = _sanitize_message(str(exc), self._token)
            raise InventoryError(
                f"Failed to resolve revision for {repo_id!r}: {message}"
            ) from None

    def list_files(
        self,
        repo_id: str,
        *,
        revision: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return file paths, expected byte sizes, and digests when available.

        Each dict includes ``path``, ``expected_size``, ``digest`` (optional
        supported digest or None), ``resolve_url``, and ``revision`` (pinned
        commit SHA). Unknown sizes raise :class:`InventoryError` rather than
        omitting the file. Auth tokens never appear in returned data.
        """
        normalized = str(repo_id).strip()
        if not normalized:
            raise ValueError("repo_id must be a non-empty string")

        pinned = self.pin_revision(normalized, revision=revision)
        api = self._get_api()
        try:
            tree: Iterable[Any] = api.list_repo_tree(
                repo_id=normalized,
                recursive=True,
                expand=False,
                revision=pinned,
                repo_type="model",
                token=self._token,
            )
            entries = list(tree)
        except Exception as exc:
            message = _sanitize_message(str(exc), self._token)
            raise InventoryError(
                f"Failed to list Hub tree for {normalized!r}: {message}"
            ) from None

        files: list[dict[str, Any]] = []
        for entry in entries:
            if _is_folder(entry):
                continue
            path = _entry_path(entry)
            size = _entry_size(entry, path)
            digest = _entry_digest(entry)
            resolve_url = self.resolve_url(
                normalized, path, revision=pinned
            )
            files.append(
                {
                    "path": path,
                    "expected_size": size,
                    "digest": digest,
                    "resolve_url": resolve_url,
                    "revision": pinned,
                }
            )

        logger.info(
            "Inventoried %s files for %s at revision %s",
            len(files),
            normalized,
            pinned,
        )
        return files

    def resolve_url(
        self,
        repo_id: str,
        path: str,
        *,
        revision: str | None = None,
    ) -> str:
        """Resolve a Hub file path to a download URL for the given revision."""
        rev = revision if revision is not None else self._revision
        return build_resolve_url(
            repo_id,
            path,
            revision=rev,
            endpoint=self._endpoint,
        )
