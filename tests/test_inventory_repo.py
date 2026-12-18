"""Hub inventory: pagination, digests, private auth, missing sizes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Iterator
from unittest.mock import MagicMock

import pytest

from hf_pull.application.inventory_repo import inventory_repo
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.hub_client import HubClient, InventoryError


def _file(
    path: str,
    size: int,
    *,
    lfs: Any | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(path=path, size=size, lfs=lfs, type="file")


def _folder(path: str) -> SimpleNamespace:
    return SimpleNamespace(path=path, type="directory", tree_id="tree")


def _api_with_tree(
    entries: list[Any],
    *,
    sha: str = "abc123deadbeef",
) -> MagicMock:
    api = MagicMock()
    api.repo_info.return_value = SimpleNamespace(sha=sha)
    # Force pin_revision onto repo_info (MagicMock would invent resolve_revision).
    api.resolve_revision = None
    api.list_repo_tree.return_value = list(entries)
    return api


def test_inventory_nested_and_zero_byte_files() -> None:
    api = _api_with_tree(
        [
            _folder("weights"),
            _file("weights/nested.bin", 2048),
            _file("empty.txt", 0),
            _file("root.json", 12),
        ],
        sha="rev001",
    )
    client = HubClient(api=api, revision="main")

    files = inventory_repo("org/model", client=client, revision="main")

    by_path = {f.path: f for f in files}
    assert set(by_path) == {"weights/nested.bin", "empty.txt", "root.json"}
    assert by_path["empty.txt"].expected_size == 0
    assert by_path["weights/nested.bin"].expected_size == 2048
    assert by_path["root.json"].resolve_url == (
        "https://huggingface.co/org/model/resolve/rev001/root.json"
    )
    assert by_path["weights/nested.bin"].resolve_url == (
        "https://huggingface.co/org/model/resolve/rev001/weights/nested.bin"
    )
    assert all(f.revision == "rev001" for f in files)


def test_inventory_lfs_digest_metadata() -> None:
    sha256 = "d88b0d6a6ff9c3f8151f9d3228f57092aaea997f09af009eefd7373a77b5abb9"
    api = _api_with_tree(
        [
            _file(
                "model.safetensors",
                497764107,
                lfs=SimpleNamespace(
                    size=497764107,
                    sha256=sha256,
                    pointer_size=134,
                ),
            ),
            _file("config.json", 100, lfs=None),
        ],
        sha="cafef00d",
    )
    client = HubClient(api=api)

    files = inventory_repo("org/weights", client=client)
    by_path = {f.path: f for f in files}

    assert by_path["model.safetensors"].digest == f"sha256:{sha256}"
    # Plain Git blob OID is not a supported content digest.
    assert by_path["config.json"].digest is None


def test_inventory_truncated_lfs_digest_treated_as_absent() -> None:
    """Truncated hex must not become a Verification digest (exact 64 required)."""
    truncated = "d88b0d6a6ff9c3f8151f9d3228f57092"  # 32 hex chars, not 64
    api = _api_with_tree(
        [
            _file(
                "truncated.bin",
                1000,
                lfs=SimpleNamespace(size=1000, sha256=truncated),
            ),
            _file(
                "oid-short.bin",
                2000,
                lfs={"oid": "abc123", "size": 2000},
            ),
        ],
        sha="truncsha",
    )
    client = HubClient(api=api)

    files = inventory_repo("org/trunc", client=client)
    by_path = {f.path: f for f in files}

    assert by_path["truncated.bin"].digest is None
    assert by_path["oid-short.bin"].digest is None


def test_inventory_oversized_lfs_digest_treated_as_absent() -> None:
    """More than 64 hex characters is malformed; treat as no digest."""
    oversized = "a" * 65
    api = _api_with_tree(
        [
            _file(
                "long.bin",
                50,
                lfs=SimpleNamespace(size=50, sha256=oversized),
            ),
        ],
        sha="longsha",
    )
    client = HubClient(api=api)

    files = inventory_repo("org/long", client=client)
    assert files[0].digest is None


def test_inventory_paginated_hub_tree() -> None:
    """list_repo_tree may yield across pages; inventory must keep every file."""

    page1 = [_file(f"page1/{i}.bin", 100 + i) for i in range(3)]
    page2 = [_file(f"page2/{i}.bin", 200 + i) for i in range(2)]

    def paginated_tree(**kwargs: Any) -> Iterator[Any]:
        del kwargs
        yield from page1
        yield from page2

    api = MagicMock()
    api.repo_info.return_value = SimpleNamespace(sha="page-sha")
    api.resolve_revision = None
    api.list_repo_tree.side_effect = paginated_tree

    client = HubClient(api=api)
    files = inventory_repo("org/paged", client=client)

    assert [f.path for f in files] == [
        "page1/0.bin",
        "page1/1.bin",
        "page1/2.bin",
        "page2/0.bin",
        "page2/1.bin",
    ]
    api.list_repo_tree.assert_called_once()
    call_kwargs = api.list_repo_tree.call_args.kwargs
    assert call_kwargs["revision"] == "page-sha"
    assert call_kwargs["recursive"] is True


def test_missing_size_is_inventory_error_not_omission() -> None:
    missing = SimpleNamespace(path="no-size.bin", lfs=None, type="file")
    # Explicitly no size attribute.
    assert not hasattr(missing, "size")
    api = _api_with_tree([_file("ok.bin", 1), missing])
    client = HubClient(api=api)

    with pytest.raises(InventoryError, match="missing size"):
        inventory_repo("org/bad", client=client)


def test_none_size_is_inventory_error() -> None:
    api = _api_with_tree(
        [SimpleNamespace(path="none.bin", size=None, lfs=None, type="file")]
    )
    client = HubClient(api=api)

    with pytest.raises(InventoryError, match="missing size"):
        client.list_files("org/bad")


def test_fractional_size_is_inventory_error_not_truncated() -> None:
    """Fractional byte counts must not become int() truncations (1.5 → 1)."""
    api = _api_with_tree(
        [SimpleNamespace(path="frac.bin", size=1.5, lfs=None, type="file")]
    )
    client = HubClient(api=api)

    with pytest.raises(InventoryError, match="non-integer size"):
        inventory_repo("org/bad", client=client)


def test_boolean_size_is_inventory_error() -> None:
    """bool is a subclass of int; True/False must not become expected sizes 1/0."""
    for bogus in (True, False):
        api = _api_with_tree(
            [
                SimpleNamespace(
                    path="bool.bin", size=bogus, lfs=None, type="file"
                )
            ]
        )
        client = HubClient(api=api)

        with pytest.raises(InventoryError, match="non-integer size"):
            inventory_repo("org/bad", client=client)


def test_mapping_fractional_and_boolean_size_rejected() -> None:
    """Dict tree entries follow the same strict integer-size rule."""
    api = _api_with_tree(
        [{"path": "m-frac.bin", "size": 2.9, "type": "file"}]
    )
    client = HubClient(api=api)
    with pytest.raises(InventoryError, match="non-integer size"):
        client.list_files("org/bad")

    api = _api_with_tree(
        [{"path": "m-bool.bin", "size": True, "type": "file"}]
    )
    client = HubClient(api=api)
    with pytest.raises(InventoryError, match="non-integer size"):
        client.list_files("org/bad")


def test_whole_float_size_is_inventory_error() -> None:
    """Even 1.0 must not be coerced; Hub sizes must be integer byte counts."""
    api = _api_with_tree(
        [SimpleNamespace(path="whole.bin", size=1.0, lfs=None, type="file")]
    )
    client = HubClient(api=api)

    with pytest.raises(InventoryError, match="non-integer size"):
        client.list_files("org/bad")


def test_private_token_used_but_never_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "hf_super_secret_token_do_not_leak"
    monkeypatch.delenv("HF_TOKEN", raising=False)

    api = _api_with_tree([_file("private.bin", 50)], sha="privsha")
    client = HubClient(token=secret, api=api)

    files = client.list_files("private/model")
    payload = inventory_repo("private/model", client=client)

    assert files[0]["path"] == "private.bin"
    assert isinstance(payload[0], RepoFile)

    serialized = repr(files) + str(files) + repr(payload) + str(payload)
    serialized += repr(client) + str(client)
    assert secret not in serialized
    assert "hf_super_secret" not in serialized

    # Token is forwarded on Hub calls for gated/private access.
    assert api.repo_info.call_args.kwargs.get("token") == secret
    assert api.list_repo_tree.call_args.kwargs.get("token") == secret


def test_token_from_env_when_constructing_default_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "hf_env_token_value"
    monkeypatch.setenv("HF_TOKEN", secret)

    constructed: dict[str, Any] = {}

    class FakeApi:
        def __init__(self, **kwargs: Any) -> None:
            constructed.update(kwargs)

        def repo_info(self, **kwargs: Any) -> SimpleNamespace:
            del kwargs
            return SimpleNamespace(sha="envsha")

        def list_repo_tree(self, **kwargs: Any) -> list[Any]:
            del kwargs
            return [_file("a.bin", 3)]

    monkeypatch.setattr(
        "huggingface_hub.HfApi",
        FakeApi,
    )

    result = inventory_repo("org/from-env", revision="main")
    assert len(result) == 1
    assert result[0].path == "a.bin"
    assert constructed.get("token") == secret
    assert secret not in repr(result)
    assert secret not in str(result)


def test_resolve_url_pins_revision() -> None:
    client = HubClient(revision="main")
    url = client.resolve_url("org/m", "a/b.bin", revision="deadbeef")
    assert url == "https://huggingface.co/org/m/resolve/deadbeef/a/b.bin"


def test_hub_error_message_does_not_echo_token() -> None:
    secret = "hf_leak_candidate_token"
    api = MagicMock()
    api.repo_info.side_effect = RuntimeError(f"auth failed for {secret}")
    api.resolve_revision = None
    client = HubClient(token=secret, api=api)

    with pytest.raises(InventoryError) as exc_info:
        client.list_files("org/x")

    assert secret not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_empty_repo_id_rejected() -> None:
    with pytest.raises(ValueError, match="repo_id"):
        inventory_repo("  ")
