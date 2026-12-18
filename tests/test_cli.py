from hf_pull.cli import main


def test_main_ok(tmp_path, monkeypatch, capsys):
    app = tmp_path / "app"
    monkeypatch.setattr(
        "hf_pull.paths.get_app_dir",
        lambda: app,
    )
    assert main([]) == 0
    assert app.is_dir()
    assert (app / ".env").is_file()
    assert (app / "config.yaml").is_file()
    assert (app / "logs").is_dir()
    assert list((app / "logs").glob("session-*.log"))
    err = capsys.readouterr().err
    assert "Log file:" in err


def test_seed_does_not_overwrite(tmp_path, monkeypatch):
    from hf_pull.paths import ensure_app_dir

    app = tmp_path / "app"
    monkeypatch.setattr(
        "hf_pull.paths.get_app_dir",
        lambda: app,
    )
    ensure_app_dir()
    (app / ".env").write_text("KEEP_SECRET=1\n", encoding="utf-8")
    (app / "config.yaml").write_text("keep: true\n", encoding="utf-8")
    ensure_app_dir()
    assert (app / ".env").read_text(encoding="utf-8") == "KEEP_SECRET=1\n"
    assert (app / "config.yaml").read_text(encoding="utf-8") == "keep: true\n"


def test_daemon_help(capsys):
    try:
        main(["daemon", "--help"])
    except SystemExit as exc:
        assert exc.code == 0
    out = capsys.readouterr().out
    assert "install" in out
    assert "run" in out
