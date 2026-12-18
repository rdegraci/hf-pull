"""HubClient: Hugging Face Hub inventory and URL resolution."""

from __future__ import annotations

from typing import Any


class HubClient:
    """List repository files and expected byte sizes, expose digests when available,
    and resolve Hub file URLs. Authenticate gated and private repositories using
    HF_TOKEN from the process environment or app-dir .env.
    """

    def list_files(self, repo_id: str) -> list[dict[str, Any]]:
        """Return file paths, expected byte sizes, and digests when available."""
        raise NotImplementedError

    def resolve_url(self, repo_id: str, path: str) -> str:
        """Resolve a Hub file path to a download URL."""
        raise NotImplementedError
