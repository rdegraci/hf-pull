"""Operator config: seed examples, validate settings, token precedence."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from hf_pull.paths import (
    DEFAULT_CHUNK_BYTES,
    DEFAULT_HANG_TIMEOUT_SECONDS,
    DEFAULT_HASH_VERIFY,
    DEFAULT_HOST,
    DEFAULT_MAX_RETRIES,
    DEFAULT_PORT,
    DEFAULT_SIZE_THRESHOLD_BYTES,
    ensure_app_dir,
    load_operator_config,
    packaged_example_bytes,
    printable_operator_config,
)


def _point_app_dir(monkeypatch, app: Path) -> Path:
    monkeypatch.setattr("hf_pull.paths.get_app_dir", lambda: app)
    return app


def test_seed_copies_packaged_examples_byte_for_byte(tmp_path, monkeypatch):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    ensure_app_dir()

    assert (app / ".env").read_bytes() == packaged_example_bytes("dot_env.example")
    assert (app / "config.yaml").read_bytes() == packaged_example_bytes(
        "config.yaml.example"
    )


def test_seed_does_not_overwrite_existing_files(tmp_path, monkeypatch):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    ensure_app_dir()
    (app / ".env").write_text("HF_TOKEN=keep-me\n", encoding="utf-8")
    (app / "config.yaml").write_text("host: \"10.0.0.1\"\nport: 9999\n", encoding="utf-8")

    ensure_app_dir()

    assert (app / ".env").read_text(encoding="utf-8") == "HF_TOKEN=keep-me\n"
    assert (app / "config.yaml").read_text(encoding="utf-8") == (
        "host: \"10.0.0.1\"\nport: 9999\n"
    )


def test_seed_preserves_file_created_between_check_and_publish(
    tmp_path, monkeypatch
):
    """Live bytes must survive if the file appears after exists() and before write."""
    from hf_pull.paths import _copy_if_missing

    app = _point_app_dir(monkeypatch, tmp_path / "app")
    app.mkdir(parents=True, exist_ok=True)
    destination = app / ".env"
    live_bytes = b"HF_TOKEN=created-during-race\n"
    real_exists = Path.exists
    planted = {"done": False}

    def exists_then_plant(self: Path) -> bool:
        if self == destination and not planted["done"]:
            planted["done"] = True
            destination.write_bytes(live_bytes)
            return False
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", exists_then_plant)
    _copy_if_missing("dot_env.example", destination)

    assert destination.read_bytes() == live_bytes
    assert destination.read_bytes() != packaged_example_bytes("dot_env.example")


def test_load_defaults_and_empty_dest_dir(tmp_path, monkeypatch):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    monkeypatch.delenv("HF_TOKEN", raising=False)

    config = load_operator_config()

    assert config.host == DEFAULT_HOST
    assert config.port == DEFAULT_PORT
    assert config.dest_dir == (app / "downloads").resolve()
    assert config.max_retries == DEFAULT_MAX_RETRIES
    assert config.chunk_bytes == DEFAULT_CHUNK_BYTES
    assert config.size_threshold_bytes == DEFAULT_SIZE_THRESHOLD_BYTES
    assert config.hang_timeout_seconds == DEFAULT_HANG_TIMEOUT_SECONDS
    assert config.hash_verify is DEFAULT_HASH_VERIFY
    assert config.hf_token is None


def test_load_custom_settings(tmp_path, monkeypatch):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    ensure_app_dir()
    payload = {
        "host": "127.0.0.1",
        "port": 4000,
        "download": {
            "dest_dir": str(tmp_path / "models"),
            "max_retries": 3,
            "chunk_bytes": 1024,
            "size_threshold_bytes": 1000,
            "hang_timeout_seconds": 30.5,
            "hash_verify": True,
        },
    }
    (app / "config.yaml").write_text(
        yaml.safe_dump(payload),
        encoding="utf-8",
    )
    (app / ".env").write_text("HF_TOKEN=from-file\n", encoding="utf-8")

    config = load_operator_config()

    assert config.port == 4000
    assert config.dest_dir == (tmp_path / "models").resolve()
    assert config.max_retries == 3
    assert config.chunk_bytes == 1024
    assert config.size_threshold_bytes == 1000
    assert config.hang_timeout_seconds == 30.5
    assert config.hash_verify is True
    assert config.hf_token == "from-file"


def test_process_hf_token_overrides_dotenv(tmp_path, monkeypatch):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    ensure_app_dir()
    (app / ".env").write_text("HF_TOKEN=from-file\n", encoding="utf-8")
    monkeypatch.setenv("HF_TOKEN", "from-process")

    config = load_operator_config()

    assert config.hf_token == "from-process"


def test_printable_config_omits_token(tmp_path, monkeypatch):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    ensure_app_dir()
    (app / ".env").write_text("HF_TOKEN=super-secret\n", encoding="utf-8")
    monkeypatch.delenv("HF_TOKEN", raising=False)

    config = load_operator_config()
    printable = printable_operator_config(config)
    rendered = yaml.safe_dump(dict(printable))

    assert "super-secret" not in rendered
    assert "HF_TOKEN" not in printable
    assert "hf_token" not in printable
    assert printable["hf_token_set"] is True
    assert printable["host"] == DEFAULT_HOST
    assert printable["port"] == DEFAULT_PORT
    assert printable["download"]["dest_dir"] == str((app / "downloads").resolve())


@pytest.mark.parametrize(
    ("patch", "match"),
    [
        ({"port": 0}, "port"),
        ({"port": 70000}, "port"),
        ({"host": ""}, "host"),
        ({"download": {"max_retries": -1}}, "max_retries"),
        ({"download": {"chunk_bytes": 0}}, "chunk_bytes"),
        ({"download": {"size_threshold_bytes": 0}}, "size_threshold_bytes"),
        ({"download": {"hang_timeout_seconds": 0}}, "hang_timeout_seconds"),
        ({"download": {"hang_timeout_seconds": -5}}, "hang_timeout_seconds"),
        ({"download": {"hang_timeout_seconds": float("nan")}}, "hang_timeout_seconds"),
        ({"download": {"hang_timeout_seconds": float("inf")}}, "hang_timeout_seconds"),
        ({"download": {"hash_verify": "maybe"}}, "hash_verify"),
        ({"download": "not-a-map"}, "download"),
    ],
)
def test_invalid_settings_raise(tmp_path, monkeypatch, patch, match):
    app = _point_app_dir(monkeypatch, tmp_path / "app")
    ensure_app_dir()
    base = {
        "host": "127.0.0.1",
        "port": 3066,
        "download": {
            "dest_dir": "",
            "max_retries": 5,
            "chunk_bytes": 8388608,
            "size_threshold_bytes": DEFAULT_SIZE_THRESHOLD_BYTES,
            "hang_timeout_seconds": 120,
            "hash_verify": False,
        },
    }
    if "download" in patch and isinstance(patch["download"], dict):
        base["download"].update(patch["download"])
    else:
        base.update(patch)
    (app / "config.yaml").write_text(yaml.safe_dump(base), encoding="utf-8")

    with pytest.raises(ValueError, match=match):
        load_operator_config()


def test_example_config_documents_new_knobs():
    text = packaged_example_bytes("config.yaml.example").decode("utf-8")
    data = yaml.safe_load(text)
    download = data["download"]
    assert data["host"] == "127.0.0.1"
    assert data["port"] == 3066
    assert download["dest_dir"] == ""
    assert download["max_retries"] == 5
    assert download["chunk_bytes"] == 8388608
    assert download["size_threshold_bytes"] == DEFAULT_SIZE_THRESHOLD_BYTES
    assert download["hang_timeout_seconds"] == DEFAULT_HANG_TIMEOUT_SECONDS
    assert download["hash_verify"] is False
