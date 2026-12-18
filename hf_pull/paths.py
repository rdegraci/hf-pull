from __future__ import annotations

import os
import shutil
import sys
from importlib.resources import as_file, files
from pathlib import Path

APP_NAME = "hf_pull"

_SEED_PAIRS = (
    ("dot_env.example", ".env"),
    ("config.yaml.example", "config.yaml"),
)


def get_app_dir() -> Path:
    """Return the per-user app directory for config and local state."""
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / APP_NAME
    elif sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata if appdata else Path.home()) / APP_NAME
    else:
        xdg_config = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg_config if xdg_config else Path.home() / ".config") / APP_NAME
    return base


def _copy_if_missing(example_name: str, destination: Path) -> None:
    """Copy packaged example into place only when the destination does not exist."""
    if destination.exists():
        return

    try:
        ref = files("hf_pull").joinpath(example_name)
        with as_file(ref) as path:
            if path.is_file():
                shutil.copyfile(path, destination)
                return
    except (FileNotFoundError, ModuleNotFoundError, TypeError, AttributeError):
        pass

    candidate = Path(__file__).resolve().parent / example_name
    if candidate.is_file():
        shutil.copyfile(candidate, destination)
        return

    raise FileNotFoundError(
        f"Missing {example_name}; reinstall hf-pull or restore the example file."
    )


def ensure_app_dir() -> Path:
    """
    Create the app dir and seed .env / config.yaml from examples if missing.

    Never overwrites existing user files.
    """
    path = get_app_dir()
    path.mkdir(parents=True, exist_ok=True)
    (path / "logs").mkdir(parents=True, exist_ok=True)
    for example_name, dest_name in _SEED_PAIRS:
        _copy_if_missing(example_name, path / dest_name)
    return path
