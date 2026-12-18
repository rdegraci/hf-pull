"""get_settings: load operator knobs for the Settings page (no secrets)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hf_pull.paths import (
    ensure_app_dir,
    hf_token_from_process_env,
    load_operator_config,
    raw_dest_dir_setting,
)


def get_settings(*, app_dir: Path | None = None) -> dict[str, Any]:
    """Return Settings form fields derived from the live operator config.

    Never includes the raw ``HF_TOKEN`` value — only whether a token is set and
    whether the process environment overrides the app-dir ``.env``.
    """
    root = ensure_app_dir() if app_dir is None else Path(app_dir)
    config = load_operator_config(root)
    dest_raw = raw_dest_dir_setting(root)
    return {
        "app_dir": str(root),
        "host": config.host,
        "port": config.port,
        "dest_dir": dest_raw,
        "dest_dir_resolved": str(config.dest_dir),
        "max_retries": config.max_retries,
        "chunk_bytes": config.chunk_bytes,
        "size_threshold_bytes": config.size_threshold_bytes,
        "hang_timeout_seconds": config.hang_timeout_seconds,
        "hash_verify": config.hash_verify,
        "hf_token_set": bool(config.hf_token),
        "hf_token_from_process": hf_token_from_process_env(),
    }
