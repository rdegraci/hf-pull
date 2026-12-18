"""select_transfer_path: apply PathPolicy and expose the chosen path."""

from __future__ import annotations

from typing import Any


def select_transfer_path(expected_size: int, **kwargs: Any) -> str:
    """Apply PathPolicy to a file and expose the selected transfer path for
    status and logging.
    """
    raise NotImplementedError
