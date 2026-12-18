"""select_transfer_path: apply PathPolicy and expose the chosen path."""

from __future__ import annotations

from typing import Any

from hf_pull.domain.path_policy import PathPolicy

# Documented kwargs accepted by :func:`select_transfer_path`. Callers that
# forward a shared orchestration bag should pass only these keys.
SELECT_TRANSFER_PATH_KWARGS = frozenset(
    {"policy", "threshold_bytes", "size_threshold_bytes"}
)


def select_path_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Return the subset of ``kwargs`` safe to forward to select_transfer_path."""
    return {key: kwargs[key] for key in SELECT_TRANSFER_PATH_KWARGS if key in kwargs}


def select_transfer_path(expected_size: int, **kwargs: Any) -> str:
    """Apply PathPolicy to a file and expose the selected transfer path for
    status and logging.

    Optional kwargs:
    - ``policy``: a :class:`PathPolicy` instance to use as-is
    - ``threshold_bytes`` / ``size_threshold_bytes``: operator override for the
      size threshold (ignored when ``policy`` is provided)

    Unknown keywords raise :class:`TypeError` so misspelled overrides cannot
    silently fall back to the default threshold.
    """
    policy = kwargs.pop("policy", None)
    threshold = kwargs.pop("threshold_bytes", None)
    alias = kwargs.pop("size_threshold_bytes", None)
    if threshold is None:
        threshold = alias

    if kwargs:
        unexpected = ", ".join(sorted(kwargs))
        raise TypeError(f"unexpected keyword arguments: {unexpected}")

    if policy is None:
        if threshold is None:
            policy = PathPolicy()
        else:
            # Pass through without int() truncation so PathPolicy rejects
            # fractional overrides the same way as direct construction.
            policy = PathPolicy(threshold_bytes=threshold)
    return policy.select_path(int(expected_size))
