"""select_transfer_path: apply PathPolicy and expose the chosen path."""

from __future__ import annotations

from typing import Any

from hf_pull.domain.path_policy import PathPolicy


def select_transfer_path(expected_size: int, **kwargs: Any) -> str:
    """Apply PathPolicy to a file and expose the selected transfer path for
    status and logging.

    Optional kwargs:
    - ``policy``: a :class:`PathPolicy` instance to use as-is
    - ``threshold_bytes`` / ``size_threshold_bytes``: operator override for the
      size threshold (ignored when ``policy`` is provided)
    """
    policy = kwargs.pop("policy", None)
    if policy is None:
        threshold = kwargs.pop("threshold_bytes", None)
        if threshold is None:
            threshold = kwargs.pop("size_threshold_bytes", None)
        if threshold is None:
            policy = PathPolicy()
        else:
            # Pass through without int() truncation so PathPolicy rejects
            # fractional overrides the same way as direct construction.
            policy = PathPolicy(threshold_bytes=threshold)
    return policy.select_path(int(expected_size))
