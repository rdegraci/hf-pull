"""Scaffold slice: stubs import, raise NotImplemented where required, paths exist."""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "hf_pull"


def test_agents_md_has_product_section():
    text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "## Product" in text
    assert "HF_HUB_DISABLE_XET=1" in text
    assert "com.hf-pull.daemon" in text
    assert "## Layer map" in text
    assert "## Stub-to-path conventions" in text
    assert "## Quality gates" in text


def test_infrastructure_stubs_raise():
    from hf_pull.infrastructure.download_store import DownloadStore
    from hf_pull.infrastructure.hub_client import HubClient
    from hf_pull.infrastructure.http_transfer import HttpTransfer
    from hf_pull.infrastructure.large_file_transfer import (
        CurlUnavailableError,
        LargeFileTransfer,
    )

    # HubClient inventory + resolve URLs are implemented (inject api in tests).
    assert HubClient().resolve_url("org/model", "a.bin", revision="main") == (
        "https://huggingface.co/org/model/resolve/main/a.bin"
    )
    # HttpTransfer is implemented (isolated Xet-disabled worker); keep import smoke.
    assert callable(HttpTransfer().transfer)
    assert callable(HttpTransfer().start)
    # LargeFileTransfer curl-range path is implemented; missing curl is a hard error.
    with pytest.raises(CurlUnavailableError):
        LargeFileTransfer(curl_path="/nonexistent/curl-binary").transfer(
            url="https://example.invalid/a.bin",
            destination=Path("/tmp/a.bin"),
        )
    # DownloadStore is implemented (library rows + per-model folders).
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = DownloadStore(Path(tmp))
        repo = store.ensure_model("org/model")
        assert repo.repo_id == "org/model"
        assert store.model_dir("org/model") == repo.local_dir
        assert store.local_size("org/model") == 0
        assert store.inspect_file("org/model", "a.bin")["present"] is False
        store.remove_model("org/model")
        assert not store.has_model("org/model")


def test_domain_types_and_policy_stubs():
    from hf_pull.domain.file_status import FileStatus
    from hf_pull.domain.hang_detector import HangDetector
    from hf_pull.domain.model_repo import ModelRepo
    from hf_pull.domain.path_policy import PathPolicy
    from hf_pull.domain.repo_file import RepoFile
    from hf_pull.domain.verification import Verification
    from hf_pull.domain.work_item import WorkItem

    repo = ModelRepo(repo_id="org/model", local_dir=Path("/tmp/model"))
    assert repo.repo_id == "org/model"
    file = RepoFile(path="a.bin", expected_size=10, digest=None)
    item = WorkItem(file=file, status=FileStatus.MISSING)
    assert item.status is FileStatus.MISSING
    assert FileStatus.COMPLETE.value == "complete"
    with pytest.raises(NotImplementedError):
        PathPolicy().select_path(1)
    # HangDetector is implemented: empty samples are not hung.
    assert HangDetector(60.0).is_hung([]) is False
    # Verification is implemented: missing path fails size check (no raise).
    assert Verification().verify(Path("/tmp/a.bin"), expected_size=1) is False


def test_application_functions_are_callables_and_raise():
    from hf_pull.application import (
        build_work_queue,
        create_model,
        delete_model,
        get_model_detail,
        inventory_repo,
        list_models,
        reconcile_model,
        run_model_download,
        select_transfer_path,
        transfer_one_file,
        update_model,
        verify_file,
        watch_for_hang,
    )
    from hf_pull.domain.file_status import FileStatus
    from hf_pull.domain.repo_file import RepoFile
    from hf_pull.domain.work_item import WorkItem

    # Implemented in the reconcile/queue slice — callables with real behavior.
    assert callable(reconcile_model.reconcile_model)
    assert callable(build_work_queue.build_work_queue)
    assert build_work_queue.build_work_queue([]) == []
    assert (
        build_work_queue.build_work_queue(
            [
                WorkItem(
                    file=RepoFile(path="a.bin", expected_size=1),
                    status=FileStatus.MISSING,
                )
            ]
        )[0].file.path
        == "a.bin"
    )

    # create/update/delete/run_model_download are implemented — require store=.
    assert callable(create_model.create_model)
    assert callable(update_model.update_model)
    assert callable(delete_model.delete_model)
    assert callable(run_model_download.run_model_download)
    with pytest.raises(TypeError):
        create_model.create_model("org/model")
    with pytest.raises(TypeError):
        update_model.update_model("org/model")
    with pytest.raises(TypeError):
        delete_model.delete_model("org/model")
    with pytest.raises(TypeError):
        run_model_download.run_model_download("org/model")

    # inventory_repo is implemented — empty Hub tree via injected client.
    class _EmptyHub:
        def list_files(self, repo_id: str, **kwargs: object) -> list[dict[str, object]]:
            del repo_id, kwargs
            return []

    assert inventory_repo.inventory_repo("org/model", client=_EmptyHub()) == []

    # list_models / get_model_detail are implemented — require store=.
    assert callable(list_models.list_models)
    assert callable(get_model_detail.get_model_detail)
    with pytest.raises(TypeError):
        list_models.list_models()
    with pytest.raises(TypeError):
        get_model_detail.get_model_detail("org/model")

    # transfer_one_file / watch_for_hang are implemented (inject worker / clock).
    assert callable(transfer_one_file.transfer_one_file)
    assert callable(watch_for_hang.watch_for_hang)
    with pytest.raises(TypeError, match="destination is required"):
        transfer_one_file.transfer_one_file(
            repo_id="org/model",
            relative_path="a.bin",
            transfer_path="http",
        )
    exited = watch_for_hang.watch_for_hang(
        path=Path("/tmp/a.bin"),
        poll_worker=lambda: 0,
        stall_interval_seconds=60.0,
    )
    assert exited.hung is False
    assert exited.exit_code == 0

    modules = [
        select_transfer_path.select_transfer_path,
        verify_file.verify_file,
    ]
    for fn in modules:
        assert callable(fn)
        if fn is verify_file.verify_file:
            # verify_file is implemented: missing path fails verification.
            assert fn(path=Path("/tmp/a.bin"), expected_size=1) is False
            continue
        with pytest.raises(NotImplementedError):
            if fn is select_transfer_path.select_transfer_path:
                fn(1)
            else:
                fn("org/model")


def test_ui_template_stubs_exist():
    assert (PKG / "web" / "templates" / "model_list.html").is_file()
    assert (PKG / "web" / "templates" / "model_detail.html").is_file()
    js = (PKG / "web" / "static" / "app.js").read_text(encoding="utf-8")
    assert "function statusPoller" in js


def test_reused_modules_remain_importable():
    from hf_pull import cli, daemon, logging_setup, server

    assert callable(cli.main)
    assert callable(daemon.install)
    assert callable(logging_setup.setup_session_logging)
    assert callable(server.create_app)
