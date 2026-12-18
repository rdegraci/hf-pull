"""get_model_detail: per-file status for the model detail page."""

from __future__ import annotations

from typing import Any


def get_model_detail(repo_id: str, **kwargs: Any) -> Any:
    """Return model details and per-file path, expected size, classification,
    selected transfer path, progress, and retry count.
    """
    raise NotImplementedError
