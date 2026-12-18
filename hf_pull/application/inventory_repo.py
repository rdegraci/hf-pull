"""inventory_repo: Hub inventory of paths, sizes, and digests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.hub_client import HubClient


def _token_from_kwargs(
    token: str | None,
    app_dir: Path | None,
) -> str | None:
    """Resolve HF_TOKEN without putting it into returned inventory data."""
    if token is not None:
        stripped = token.strip()
        return stripped or None
    if app_dir is not None:
        from hf_pull.paths import _resolve_hf_token

        return _resolve_hf_token(Path(app_dir))
    return None


def inventory_repo(
    repo_id: str,
    *,
    client: Any | None = None,
    revision: str = "main",
    token: str | None = None,
    app_dir: Path | None = None,
    **kwargs: Any,
) -> list[RepoFile]:
    """Inventory a Hub model repository through HubClient and return file
    paths, expected byte sizes, and any available digests.

    Returns a revision-consistent list of :class:`RepoFile` entries (paths,
    sizes, optional supported digests, resolve URLs). Unknown Hub sizes raise
    from HubClient rather than silently omitting files. ``HF_TOKEN`` is used
    for gated/private repos and never appears in returned data.
    """
    del kwargs  # reserved for forward-compatible callers
    normalized = str(repo_id).strip()
    if not normalized:
        raise ValueError("repo_id must be a non-empty string")

    hub = client
    if hub is None:
        hub = HubClient(
            token=_token_from_kwargs(token, app_dir),
            revision=revision,
        )

    raw = hub.list_files(normalized, revision=revision)
    results: list[RepoFile] = []
    for entry in raw:
        results.append(
            RepoFile(
                path=str(entry["path"]),
                expected_size=int(entry["expected_size"]),
                digest=entry.get("digest"),
                resolve_url=entry.get("resolve_url"),
                revision=entry.get("revision"),
            )
        )
    return results
