"""delete_model: confirmed delete of folder and library record."""

from __future__ import annotations

from typing import Any


def delete_model(repo_id: str, **kwargs: Any) -> None:
    """Handle a confirmed delete, ensure no active transfer is writing to the
    model folder, and remove the folder and its library record.
    """
    raise NotImplementedError
