"""reconcile_model: classify local files against Hub inventory."""

from __future__ import annotations

from typing import Any


def reconcile_model(repo_id: str, inventory: list[Any], **kwargs: Any) -> list[Any]:
    """Compare the inventory with the local model folder and classify every
    file as complete, incomplete, or missing, recognizing already verified
    files on later runs.
    """
    raise NotImplementedError
