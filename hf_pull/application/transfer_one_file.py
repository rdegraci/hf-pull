"""transfer_one_file: one isolated, terminable transfer attempt."""

from __future__ import annotations

from typing import Any


def transfer_one_file(
    *,
    repo_id: str,
    relative_path: str,
    transfer_path: str,
    **kwargs: Any,
) -> None:
    """Run exactly one file attempt through the selected adapter as an
    isolated, terminable process or operation.
    """
    raise NotImplementedError
