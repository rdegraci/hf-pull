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
