"""LargeFileTransfer: oversized-file fallback (Xet / aria2c / range curl)."""

from __future__ import annotations

from pathlib import Path


class LargeFileTransfer:
    """Transfer one file at or above the threshold using a documented fallback:
    stabilized Xet, aria2c, or HTTP range-request curl. Treat resolve/CDN URLs
    as ordinary large-file endpoints without reimplementing Xet or opening
    excessive connections.
    """

    def transfer(
        self,
        *,
        url: str,
        destination: Path,
        expected_size: int | None = None,
    ) -> None:
        """Download one oversized file via the configured large-file path."""
        raise NotImplementedError
