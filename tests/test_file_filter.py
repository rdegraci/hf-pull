"""Per-model include patterns: parsing, matching, persistence, and wiring."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from hf_pull.application.create_model import create_model
from hf_pull.application.get_model_detail import get_model_detail
from hf_pull.application.inventory_repo import include_patterns, model_inventory
from hf_pull.application.run_model_download import (
    reset_download_states,
    run_model_download,
)
from hf_pull.application.transfer_claims import TransferClaims
from hf_pull.application.update_model import update_model
from hf_pull.domain.file_filter import parse_include, path_matches, select_files
from hf_pull.domain.repo_file import RepoFile
from hf_pull.infrastructure.download_store import DownloadStore
from hf_pull.server import create_app

_GGUF_REPO = [
    RepoFile(path="README.md", expected_size=1),
    RepoFile(path="config.json", expected_size=2),
    RepoFile(path="Model-Q4_K_M.gguf", expected_size=40),
    RepoFile(path="Model-q8_0.gguf", expected_size=80),
    RepoFile(path="Q8_0/Model-Q8_0-00001-of-00002.gguf", expected_size=50),
    RepoFile(path="Q8_0/Model-Q8_0-00002-of-00002.gguf", expected_size=30),
    RepoFile(path="BF16/Model-BF16-00001-of-00002.gguf", expected_size=160),
]


def _inventory(repo_id: str, **kwargs: Any) -> list[RepoFile]:
    del repo_id, kwargs
    return list(_GGUF_REPO)


def _paths(files: list[Any]) -> list[str]:
    return [f.path for f in files]


def test_parse_include_splits_commas_and_whitespace() -> None:
    assert parse_include(None) == ()
    assert parse_include("") == ()
    assert parse_include("  ") == ()
    assert parse_include("Q8_0, *.json\nREADME.md Q8_0") == (
        "Q8_0",
        "*.json",
        "README.md",
    )
    assert parse_include(["Q8_0", "*.json, *.md"]) == ("Q8_0", "*.json", "*.md")


def test_plain_word_matches_any_path_containing_it_case_insensitive() -> None:
    assert path_matches("Model-q8_0.gguf", ["Q8_0"])
    assert path_matches("Q8_0/Model-Q8_0-00001-of-00002.gguf", ["q8_0"])
    assert not path_matches("Model-Q4_K_M.gguf", ["Q8_0"])


def test_glob_star_crosses_folders_and_empty_selects_all() -> None:
    assert path_matches("Q8_0/a.gguf", ["*Q8_0*"])
    assert path_matches("sub/config.json", ["*.json"])
    assert not path_matches("config.json", ["*.gguf"])
    assert path_matches("anything", [])


def test_select_files_keeps_only_matches() -> None:
    selected = select_files(_GGUF_REPO, ("Q8_0", "*.json"))
    assert _paths(selected) == [
        "config.json",
        "Model-q8_0.gguf",
        "Q8_0/Model-Q8_0-00001-of-00002.gguf",
        "Q8_0/Model-Q8_0-00002-of-00002.gguf",
    ]
    mapped = select_files([{"path": "a-Q8_0.gguf"}, {"path": "b.gguf"}], ["Q8_0"])
    assert mapped == [{"path": "a-Q8_0.gguf"}]


def test_store_persists_include_across_reopen(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/m")
    assert store.get_model("org/m").include == ()

    store.update_include("org/m", ("Q8_0", "*.json"))
    reopened = DownloadStore(tmp_path / "downloads")
    assert reopened.get_model("org/m").include == ("Q8_0", "*.json")

    # Other record writes keep the patterns.
    reopened.update_inventory("org/m", [RepoFile(path="a.gguf", expected_size=1)])
    assert reopened.get_model("org/m").include == ("Q8_0", "*.json")


def test_model_inventory_filters_by_saved_patterns(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/m")
    assert len(model_inventory(_inventory, "org/m", store=store)) == len(_GGUF_REPO)

    store.update_include("org/m", ("Q8_0",))
    assert _paths(model_inventory(_inventory, "org/m", store=store)) == [
        "Model-q8_0.gguf",
        "Q8_0/Model-Q8_0-00001-of-00002.gguf",
        "Q8_0/Model-Q8_0-00002-of-00002.gguf",
    ]
    assert include_patterns(store, "org/missing") == ()


def test_create_saves_include_and_download_queues_only_matches(
    tmp_path: Path,
) -> None:
    reset_download_states()
    store = DownloadStore(tmp_path / "downloads")
    transferred: list[str] = []

    def transfer(**kwargs: Any) -> None:
        transferred.append(kwargs["relative_path"])
        dest = Path(kwargs["destination"])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x" * kwargs["expected_size"])

    def run_download(repo_id: str, **kwargs: Any) -> Any:
        return run_model_download(
            repo_id,
            select_path=lambda size, **_: "http",
            transfer=transfer,
            sleep=lambda _s: None,
            **kwargs,
        )

    repo = create_model(
        "org/gguf",
        store=store,
        inventory=_inventory,
        run_download=run_download,
        claims=TransferClaims(),
        background=False,
        include="Q8_0",
    )

    assert repo.include == ("Q8_0",)
    assert store.get_model("org/gguf").include == ("Q8_0",)
    # Largest first, and only Q8_0 files.
    assert transferred == [
        "Model-q8_0.gguf",
        "Q8_0/Model-Q8_0-00001-of-00002.gguf",
        "Q8_0/Model-Q8_0-00002-of-00002.gguf",
    ]
    assert not (store.model_dir("org/gguf") / "README.md").exists()


def test_create_with_empty_include_resets_to_whole_repo(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    claims = TransferClaims()
    noop = lambda repo_id, **kwargs: None  # noqa: E731

    create_model(
        "org/m", store=store, run_download=noop, claims=claims,
        background=False, include="Q8_0",
    )
    create_model(
        "org/m", store=store, run_download=noop, claims=claims,
        background=False, include="",
    )
    assert store.get_model("org/m").include == ()


def test_update_and_detail_use_saved_patterns(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    store.ensure_model("org/m")
    store.update_include("org/m", ("BF16",))
    queues: list[list[str]] = []

    def run_download(repo_id: str, **kwargs: Any) -> None:
        del repo_id
        queues.append([item.file.path for item in kwargs["queue"]])

    update_model(
        "org/m",
        store=store,
        inventory=_inventory,
        run_download=run_download,
        claims=TransferClaims(),
        background=False,
    )
    assert queues == [["BF16/Model-BF16-00001-of-00002.gguf"]]

    detail = get_model_detail("org/m", store=store, inventory=_inventory)
    assert detail["include"] == ("BF16",)
    assert [row["path"] for row in detail["files"]] == [
        "BF16/Model-BF16-00001-of-00002.gguf"
    ]


def test_create_form_posts_include_and_list_shows_it(tmp_path: Path) -> None:
    store = DownloadStore(tmp_path / "downloads")
    app = create_app(
        store=store,
        claims=TransferClaims(),
        run_download=lambda repo_id, **kwargs: None,
        inventory=_inventory,
        background=False,
    )
    with TestClient(app) as client:
        home = client.get("/")
        assert 'name="include"' in home.text

        created = client.post(
            "/models",
            data={"repo_id": "org/gguf", "include": "Q8_0, *.json"},
            follow_redirects=False,
        )
        assert created.status_code == 303
        assert store.get_model("org/gguf").include == ("Q8_0", "*.json")

        home = client.get("/")
        assert "Only: Q8_0, *.json" in home.text

        detail = client.get("/models/org/gguf")
        assert "Only: Q8_0, *.json" in detail.text
        assert "Model-q8_0.gguf" in detail.text
        assert "Model-Q4_K_M.gguf" not in detail.text
