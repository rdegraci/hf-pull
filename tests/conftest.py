"""Shared pytest fixtures."""

from __future__ import annotations

from typing import Iterator

import pytest

from hf_pull.application.download_slot import reset_download_slot


@pytest.fixture(autouse=True)
def _fresh_download_slot() -> Iterator[None]:
    # A background download left running by one test must not hold the
    # process-wide slot and stall the next test.
    reset_download_slot()
    yield
    reset_download_slot()
