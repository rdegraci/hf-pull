"""run_model_download: process the queue one file at a time with retries."""

from __future__ import annotations

from typing import Any


def run_model_download(repo_id: str, **kwargs: Any) -> None:
    """Process the queue one file at a time without overlapping attempts,
    back off and retry failures within download.max_retries, and record each
    file's chosen path, progress, retry count, and outcome.
    """
    raise NotImplementedError
