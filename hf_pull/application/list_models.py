"""list_models: persistent rows with on-disk size and activity state."""

from __future__ import annotations

from typing import Any


def list_models(**kwargs: Any) -> list[Any]:
    """Return persistent model rows with current on-disk size and active
    download state.
    """
    raise NotImplementedError
