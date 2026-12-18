from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any, Mapping

import yaml
from dotenv import dotenv_values

APP_NAME = "hf_pull"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3066
DEFAULT_MAX_RETRIES = 5
DEFAULT_CHUNK_BYTES = 8 * 1024 * 1024  # 8388608
# ~45 GB safety margin under the Hub ~50 GB HTTP limit.
DEFAULT_SIZE_THRESHOLD_BYTES = 45 * 1024**3
DEFAULT_HANG_TIMEOUT_SECONDS = 120.0
DEFAULT_HASH_VERIFY = False

_SEED_PAIRS = (
    ("dot_env.example", ".env"),
    ("config.yaml.example", "config.yaml"),
)


@dataclass(frozen=True)
class OperatorConfig:
    """Validated operator settings for Hub, store, path policy, and hang detection."""

    host: str
    port: int
    dest_dir: Path
    max_retries: int
    chunk_bytes: int
    size_threshold_bytes: int
    hang_timeout_seconds: float
    hash_verify: bool
    hf_token: str | None = None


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


def _publish_bytes_if_missing(data: bytes, destination: Path) -> None:
    """Write data only when destination is absent; never replace an existing file.

    Uses O_CREAT|O_EXCL so a file created after an earlier existence check wins.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(destination, flags)
    except FileExistsError:
        return
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
    except Exception:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _copy_if_missing(example_name: str, destination: Path) -> None:
    """Copy packaged example into place only when the destination does not exist."""
    if destination.exists():
        return

    try:
        ref = files("hf_pull").joinpath(example_name)
        with as_file(ref) as path:
            if path.is_file():
                _publish_bytes_if_missing(path.read_bytes(), destination)
                return
    except (FileNotFoundError, ModuleNotFoundError, TypeError, AttributeError):
        pass

    candidate = Path(__file__).resolve().parent / example_name
    if candidate.is_file():
        _publish_bytes_if_missing(candidate.read_bytes(), destination)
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


def packaged_example_bytes(example_name: str) -> bytes:
    """Return the packaged example file bytes (for seed verification / tests)."""
    try:
        ref = files("hf_pull").joinpath(example_name)
        with as_file(ref) as path:
            if path.is_file():
                return path.read_bytes()
    except (FileNotFoundError, ModuleNotFoundError, TypeError, AttributeError):
        pass

    candidate = Path(__file__).resolve().parent / example_name
    if candidate.is_file():
        return candidate.read_bytes()
    raise FileNotFoundError(
        f"Missing {example_name}; reinstall hf-pull or restore the example file."
    )


def _require_mapping(data: Any, label: str) -> dict[str, Any]:
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be a mapping")
    return data


def _as_bool(value: Any, label: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "1", "on"):
            return True
        if lowered in ("false", "no", "0", "off"):
            return False
    raise ValueError(f"{label} must be a boolean")


def _as_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{label} must be an integer")
    try:
        if isinstance(value, str):
            text = value.strip()
            if text == "" or "." in text:
                raise ValueError
            number = int(text)
        elif isinstance(value, float):
            if not value.is_integer():
                raise ValueError
            number = int(value)
        else:
            number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an integer") from exc
    return number


def _as_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{label} must be a number")
    try:
        if isinstance(value, str):
            text = value.strip()
            if text == "":
                raise ValueError
            number = float(text)
        else:
            number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a number") from exc
    return number


def _resolve_hf_token(app_dir: Path) -> str | None:
    """Process environment HF_TOKEN wins over app-dir .env."""
    process_token = os.environ.get("HF_TOKEN")
    if process_token is not None:
        stripped = process_token.strip()
        return stripped or None

    env_path = app_dir / ".env"
    if not env_path.is_file():
        return None
    values = dotenv_values(env_path)
    raw = values.get("HF_TOKEN")
    if raw is None:
        return None
    stripped = str(raw).strip()
    return stripped or None


def _resolve_dest_dir(raw: Any, app_dir: Path) -> Path:
    if raw is None:
        return (app_dir / "downloads").resolve()
    text = str(raw).strip()
    if text == "":
        return (app_dir / "downloads").resolve()
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = (app_dir / path).resolve()
    else:
        path = path.resolve()
    return path


def load_operator_config(app_dir: Path | None = None) -> OperatorConfig:
    """
    Load and validate operator config from the app dir.

    Seeds missing .env / config.yaml from packaged examples first.
    Process HF_TOKEN takes precedence over the app-dir .env value.
    Empty download.dest_dir resolves to <appdir>/downloads.
    """
    root = ensure_app_dir() if app_dir is None else app_dir
    if app_dir is not None:
        root.mkdir(parents=True, exist_ok=True)
        (root / "logs").mkdir(parents=True, exist_ok=True)
        for example_name, dest_name in _SEED_PAIRS:
            _copy_if_missing(example_name, root / dest_name)

    config_path = root / "config.yaml"
    raw: Any = {}
    if config_path.is_file():
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data = _require_mapping(raw, "config.yaml")

    host = DEFAULT_HOST
    if "host" in data and data["host"] is not None:
        host = str(data["host"]).strip()
    if not host:
        raise ValueError("host must be a non-empty string")

    port = DEFAULT_PORT
    if "port" in data and data["port"] is not None:
        port = _as_int(data["port"], "port")
    if not (1 <= port <= 65535):
        raise ValueError("port must be between 1 and 65535")

    download = _require_mapping(data.get("download"), "download")

    dest_dir = _resolve_dest_dir(download.get("dest_dir", ""), root)

    max_retries = DEFAULT_MAX_RETRIES
    if "max_retries" in download and download["max_retries"] is not None:
        max_retries = _as_int(download["max_retries"], "download.max_retries")
    if max_retries < 0:
        raise ValueError("download.max_retries must be >= 0")

    chunk_bytes = DEFAULT_CHUNK_BYTES
    if "chunk_bytes" in download and download["chunk_bytes"] is not None:
        chunk_bytes = _as_int(download["chunk_bytes"], "download.chunk_bytes")
    if chunk_bytes <= 0:
        raise ValueError("download.chunk_bytes must be > 0")

    size_threshold_bytes = DEFAULT_SIZE_THRESHOLD_BYTES
    if (
        "size_threshold_bytes" in download
        and download["size_threshold_bytes"] is not None
    ):
        size_threshold_bytes = _as_int(
            download["size_threshold_bytes"],
            "download.size_threshold_bytes",
        )
    if size_threshold_bytes <= 0:
        raise ValueError("download.size_threshold_bytes must be > 0")

    hang_timeout_seconds = DEFAULT_HANG_TIMEOUT_SECONDS
    if (
        "hang_timeout_seconds" in download
        and download["hang_timeout_seconds"] is not None
    ):
        hang_timeout_seconds = _as_float(
            download["hang_timeout_seconds"],
            "download.hang_timeout_seconds",
        )
    if not math.isfinite(hang_timeout_seconds) or hang_timeout_seconds <= 0:
        raise ValueError(
            "download.hang_timeout_seconds must be a finite number > 0"
        )

    hash_verify = DEFAULT_HASH_VERIFY
    if "hash_verify" in download and download["hash_verify"] is not None:
        hash_verify = _as_bool(download["hash_verify"], "download.hash_verify")

    return OperatorConfig(
        host=host,
        port=port,
        dest_dir=dest_dir,
        max_retries=max_retries,
        chunk_bytes=chunk_bytes,
        size_threshold_bytes=size_threshold_bytes,
        hang_timeout_seconds=hang_timeout_seconds,
        hash_verify=hash_verify,
        hf_token=_resolve_hf_token(root),
    )


def printable_operator_config(config: OperatorConfig) -> Mapping[str, Any]:
    """Return a safe mapping for display or --show-config; omits HF_TOKEN."""
    return {
        "host": config.host,
        "port": config.port,
        "download": {
            "dest_dir": str(config.dest_dir),
            "max_retries": config.max_retries,
            "chunk_bytes": config.chunk_bytes,
            "size_threshold_bytes": config.size_threshold_bytes,
            "hang_timeout_seconds": config.hang_timeout_seconds,
            "hash_verify": config.hash_verify,
        },
        "hf_token_set": bool(config.hf_token),
    }


def raw_dest_dir_setting(app_dir: Path | None = None) -> str:
    """Return the configured ``download.dest_dir`` string (empty = default)."""
    root = ensure_app_dir() if app_dir is None else Path(app_dir)
    config_path = root / "config.yaml"
    if not config_path.is_file():
        return ""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data = _require_mapping(raw, "config.yaml")
    download = _require_mapping(data.get("download"), "download")
    value = download.get("dest_dir", "")
    if value is None:
        return ""
    return str(value).strip()


def write_operator_config_yaml(
    *,
    host: str,
    port: int,
    dest_dir: str,
    max_retries: int,
    chunk_bytes: int,
    size_threshold_bytes: int,
    hang_timeout_seconds: float,
    hash_verify: bool,
    app_dir: Path | None = None,
) -> Path:
    """Overwrite app-dir ``config.yaml`` with validated operator knobs.

    Explicit Settings saves are allowed to replace the live file (unlike the
    first-run seed rule, which never overwrites).
    """
    root = ensure_app_dir() if app_dir is None else Path(app_dir)
    root.mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)

    host_text = str(host).strip()
    if not host_text:
        raise ValueError("host must be a non-empty string")
    port_number = _as_int(port, "port")
    if not (1 <= port_number <= 65535):
        raise ValueError("port must be between 1 and 65535")

    dest_text = "" if dest_dir is None else str(dest_dir).strip()
    retries = _as_int(max_retries, "download.max_retries")
    if retries < 0:
        raise ValueError("download.max_retries must be >= 0")
    chunk = _as_int(chunk_bytes, "download.chunk_bytes")
    if chunk <= 0:
        raise ValueError("download.chunk_bytes must be > 0")
    threshold = _as_int(size_threshold_bytes, "download.size_threshold_bytes")
    if threshold <= 0:
        raise ValueError("download.size_threshold_bytes must be > 0")
    hang = _as_float(hang_timeout_seconds, "download.hang_timeout_seconds")
    if not math.isfinite(hang) or hang <= 0:
        raise ValueError(
            "download.hang_timeout_seconds must be a finite number > 0"
        )
    verify = _as_bool(hash_verify, "download.hash_verify")

    # Resolve once so invalid relative/absolute paths still validate round-trip.
    _resolve_dest_dir(dest_text, root)

    payload = {
        "host": host_text,
        "port": port_number,
        "download": {
            "dest_dir": dest_text,
            "max_retries": retries,
            "chunk_bytes": chunk,
            "size_threshold_bytes": threshold,
            "hang_timeout_seconds": hang,
            "hash_verify": verify,
        },
    }
    config_path = root / "config.yaml"
    body = yaml.safe_dump(payload, default_flow_style=False, sort_keys=False)
    text = (
        "# Knobs for hf-pull (secrets stay in .env)\n"
        "# Updated by the Settings page or an operator edit.\n"
        "# Empty download.dest_dir → <appdir>/downloads\n"
        f"{body}"
    )
    config_path.write_text(text, encoding="utf-8")
    return config_path


def update_dotenv_hf_token(
    *,
    token: str | None = None,
    clear: bool = False,
    app_dir: Path | None = None,
) -> Path:
    """Update ``HF_TOKEN`` in the app-dir ``.env``.

    - ``clear=True`` writes an empty ``HF_TOKEN=``
    - otherwise a non-empty ``token`` replaces the value
    - empty ``token`` with ``clear=False`` leaves the file unchanged
    """
    root = ensure_app_dir() if app_dir is None else Path(app_dir)
    root.mkdir(parents=True, exist_ok=True)
    env_path = root / ".env"
    if not env_path.is_file():
        _copy_if_missing("dot_env.example", env_path)

    if not clear:
        if token is None or str(token).strip() == "":
            return env_path
        new_value = str(token).strip()
    else:
        new_value = ""

    lines = env_path.read_text(encoding="utf-8").splitlines(keepends=True)
    if not lines:
        lines = ["# Secrets for hf-pull\n", "HF_TOKEN=\n"]

    replaced = False
    out: list[str] = []
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("HF_TOKEN="):
            newline = "\n" if line.endswith("\n") else ""
            out.append(f"HF_TOKEN={new_value}{newline}")
            replaced = True
        else:
            out.append(line)
    if not replaced:
        if out and not out[-1].endswith("\n"):
            out[-1] = out[-1] + "\n"
        out.append(f"HF_TOKEN={new_value}\n")
    env_path.write_text("".join(out), encoding="utf-8")
    return env_path


def hf_token_from_process_env() -> bool:
    """True when the process environment supplies a non-empty HF_TOKEN."""
    value = os.environ.get("HF_TOKEN")
    return bool(value and value.strip())
