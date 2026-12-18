"""select_transfer_path / PathPolicy: threshold boundaries and labels."""

from __future__ import annotations

import pytest

from hf_pull.application.select_transfer_path import select_transfer_path
from hf_pull.domain.path_policy import (
    DEFAULT_SIZE_THRESHOLD_BYTES,
    TRANSFER_PATH_HTTP,
    TRANSFER_PATH_LARGE_FILE,
    PathPolicy,
)


def test_default_threshold_is_45_billion_bytes():
    assert DEFAULT_SIZE_THRESHOLD_BYTES == 45_000_000_000
    assert PathPolicy().threshold_bytes == 45_000_000_000


def test_default_threshold_boundary_strictly_below_at_and_above():
    policy = PathPolicy()
    below = DEFAULT_SIZE_THRESHOLD_BYTES - 1
    at = DEFAULT_SIZE_THRESHOLD_BYTES
    above = DEFAULT_SIZE_THRESHOLD_BYTES + 1

    assert policy.select_path(below) == TRANSFER_PATH_HTTP
    assert policy.select_path(at) == TRANSFER_PATH_LARGE_FILE
    assert policy.select_path(above) == TRANSFER_PATH_LARGE_FILE

    assert select_transfer_path(below) == TRANSFER_PATH_HTTP
    assert select_transfer_path(at) == TRANSFER_PATH_LARGE_FILE
    assert select_transfer_path(above) == TRANSFER_PATH_LARGE_FILE


def test_custom_threshold_boundary_strictly_below_at_and_above():
    custom = 1_000
    policy = PathPolicy(threshold_bytes=custom)

    assert policy.select_path(custom - 1) == TRANSFER_PATH_HTTP
    assert policy.select_path(custom) == TRANSFER_PATH_LARGE_FILE
    assert policy.select_path(custom + 1) == TRANSFER_PATH_LARGE_FILE

    assert select_transfer_path(custom - 1, threshold_bytes=custom) == TRANSFER_PATH_HTTP
    assert select_transfer_path(custom, threshold_bytes=custom) == TRANSFER_PATH_LARGE_FILE
    assert (
        select_transfer_path(custom + 1, threshold_bytes=custom)
        == TRANSFER_PATH_LARGE_FILE
    )


def test_size_threshold_bytes_kwarg_overrides_default():
    custom = 500
    assert select_transfer_path(499, size_threshold_bytes=custom) == TRANSFER_PATH_HTTP
    assert (
        select_transfer_path(500, size_threshold_bytes=custom)
        == TRANSFER_PATH_LARGE_FILE
    )


def test_policy_kwarg_uses_supplied_policy():
    policy = PathPolicy(threshold_bytes=10)
    assert select_transfer_path(9, policy=policy) == TRANSFER_PATH_HTTP
    assert select_transfer_path(10, policy=policy) == TRANSFER_PATH_LARGE_FILE


def test_path_labels_are_stable_strings():
    assert TRANSFER_PATH_HTTP == "http"
    assert TRANSFER_PATH_LARGE_FILE == "large_file"
    assert PathPolicy().select_path(0) == "http"
    assert PathPolicy().select_path(DEFAULT_SIZE_THRESHOLD_BYTES) == "large_file"


def test_zero_or_negative_threshold_rejected():
    with pytest.raises(ValueError, match="threshold_bytes"):
        PathPolicy(threshold_bytes=0)
    with pytest.raises(ValueError, match="threshold_bytes"):
        PathPolicy(threshold_bytes=-1)


def test_fractional_threshold_rejected_by_path_policy_and_overrides():
    """Fractional overrides must not truncate and disagree on routing.

    Historically ``select_transfer_path(..., threshold_bytes=1000.5)`` used
    ``int(1000.5)`` → 1000 so a 1000-byte file became large_file, while
    ``PathPolicy(threshold_bytes=1000.5)`` kept 1000.5 and routed that file to
    http. Both entry points must reject the fractional count instead.
    """
    fractional = 1000.5

    with pytest.raises(ValueError, match="whole number of bytes"):
        PathPolicy(threshold_bytes=fractional)

    with pytest.raises(ValueError, match="whole number of bytes"):
        select_transfer_path(1000, threshold_bytes=fractional)

    with pytest.raises(ValueError, match="whole number of bytes"):
        select_transfer_path(1000, size_threshold_bytes=fractional)


def test_whole_float_threshold_accepted_as_integer_bytes():
    """A whole float such as 1000.0 is a valid byte threshold."""
    policy = PathPolicy(threshold_bytes=1000.0)
    assert policy.threshold_bytes == 1000
    assert policy.select_path(999) == TRANSFER_PATH_HTTP
    assert policy.select_path(1000) == TRANSFER_PATH_LARGE_FILE
    assert select_transfer_path(999, threshold_bytes=1000.0) == TRANSFER_PATH_HTTP
    assert (
        select_transfer_path(1000, threshold_bytes=1000.0)
        == TRANSFER_PATH_LARGE_FILE
    )


def test_boolean_threshold_rejected():
    with pytest.raises(ValueError, match="threshold_bytes must be an integer"):
        PathPolicy(threshold_bytes=True)
    with pytest.raises(ValueError, match="threshold_bytes must be an integer"):
        select_transfer_path(1, threshold_bytes=False)


def test_misspelled_threshold_override_rejected():
    """Misspelled overrides must not silently use the default threshold.

    ``size_threshold_byte`` (missing trailing ``s``) used to be ignored, so
    ``select_transfer_path(1000, size_threshold_byte=1000)`` returned ``http``
    under the 45 GB default. With the documented ``size_threshold_bytes`` name,
    the same size selects ``large_file``.
    """
    with pytest.raises(TypeError, match="unexpected keyword arguments"):
        select_transfer_path(1000, size_threshold_byte=1000)

    assert (
        select_transfer_path(1000, size_threshold_bytes=1000)
        == TRANSFER_PATH_LARGE_FILE
    )


def test_policy_kwarg_still_takes_precedence_over_threshold_overrides():
    policy = PathPolicy(threshold_bytes=10)
    assert (
        select_transfer_path(9, policy=policy, threshold_bytes=1_000_000)
        == TRANSFER_PATH_HTTP
    )
    assert (
        select_transfer_path(10, policy=policy, size_threshold_bytes=1)
        == TRANSFER_PATH_LARGE_FILE
    )
