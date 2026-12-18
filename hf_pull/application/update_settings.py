"""update_settings: validate and persist operator knobs from Settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hf_pull.application.get_settings import get_settings
from hf_pull.paths import (
    ensure_app_dir,
    load_operator_config,
    update_dotenv_hf_token,
    write_operator_config_yaml,
)


def update_settings(
    *,
    host: str,
    port: int | str,
    dest_dir: str = "",
    max_retries: int | str = 5,
    chunk_bytes: int | str = 8388608,
    size_threshold_bytes: int | str = 45 * 1024**3,
    hang_timeout_seconds: float | str = 120,
    hash_verify: bool | str = False,
    hf_token: str | None = None,
    clear_hf_token: bool = False,
    app_dir: Path | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Write ``config.yaml`` (and optionally ``.env`` HF_TOKEN) then reload.

    Empty ``hf_token`` leaves the existing secret unchanged unless
    ``clear_hf_token`` is true. Returns the same safe mapping as
    :func:`get_settings`.
    """
    del kwargs  # forward-compatible callers
    root = ensure_app_dir() if app_dir is None else Path(app_dir)

    write_operator_config_yaml(
        host=host,
        port=port,
        dest_dir=dest_dir,
        max_retries=max_retries,
        chunk_bytes=chunk_bytes,
        size_threshold_bytes=size_threshold_bytes,
        hang_timeout_seconds=hang_timeout_seconds,
        hash_verify=hash_verify,
        app_dir=root,
    )
    update_dotenv_hf_token(
        token=hf_token,
        clear=clear_hf_token,
        app_dir=root,
    )
    # Round-trip through the loader so invalid combinations still surface.
    load_operator_config(root)
    return get_settings(app_dir=root)
