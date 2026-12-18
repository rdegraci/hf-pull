"""HttpTransfer: Xet-disabled Hub HTTP download for sub-threshold files."""

from __future__ import annotations

from pathlib import Path


class HttpTransfer:
    """Transfer one sub-threshold file through the official Hugging Face Hub
    client in an isolated operation with HF_HUB_DISABLE_XET=1.
    """

    def transfer(
        self,
        *,
        repo_id: str,
        remote_path: str,
        destination: Path,
    ) -> None:
        """Download one file via the Hub client with Xet disabled."""
        raise NotImplementedError
