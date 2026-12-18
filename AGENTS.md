# AGENTS.md

Guidance for agents working on hf-pull. Product fidelity is authoritative over
paraphrases in stubs or prior code.

## Product

Goals
- Reliably acquire complete Hugging Face Hub model repositories into one operator-chosen root download folder (default empty `download.dest_dir` → `<appdir>/downloads`)
- Treat Hub resolve/CDN URLs as ordinary large-file endpoints; do not re-implement Xet
- Inventory a repo (file list + sizes) via Hub API / resolve endpoints, then reconcile against the local model folder
- Classify every file as complete, incomplete, or missing; skip already-verified files on any later run (full resume)
- Build a largest-first work queue so the most failure-prone shards fail early, not after hours of smaller work
- Size-based path selection (configurable threshold; default ~45 GB safety margin under the Hub ~50 GB HTTP limit):
  - File under threshold → force HTTP path with `HF_HUB_DISABLE_XET=1` via the official Hub client
  - File at/above threshold → stabilized Xet settings or external large-file tool (aria2c / HTTP range-request curl)
- Transfer exactly one file at a time as an isolated process/operation
- Hang detection: watch on-disk size growth; if no progress for a configurable interval, terminate, back off, retry (honor `download.max_retries`)
- Verify final byte size before marking the file complete; content hashing runs only from the Verify button (Hub SHA-256 for LFS files, Git blob hash for small files)
- Cancel stops a running download or Verify for one model
- Localhost web UI for a persistent model library: list, create, detail, update, delete
- Settings page for all operator knobs (download directory, transfer, bind, HF_TOKEN)
- Live Size column: idle shows on-disk GB; active appends ` downloading` (e.g. `115.342 GB downloading`)
- Survive server or browser restarts; reopening the UI and choosing Update resumes cleanly
- Auth for gated/private repos via `HF_TOKEN` (process env or app-dir `.env`; Settings field)

## Non-goals
- General-purpose Hub client (repo browse/search, upload, Spaces, dataset-centric UX, model cards as a product surface)
- Re-implementing Xet, content-defined chunking, or Hub CDN internals
- Node, npm, yarn, pnpm, JS bundlers, or any CDN-loaded JS/CSS
- Any third-party browser library except vendored Bootstrap CSS + Bootstrap JavaScript
- Multi-file parallel downloads inside one model (parked for later waves)
- Non-loopback bind (`0.0.0.0`) as a product feature — loopback only unless the operator explicitly overrides
- Hash-first verification when digests are unavailable
- Non-Hub download sources in this wave

## Stack
- Language/runtime: Python `>=3.10`; installable package `hf_pull`; console script `hf-pull`
- Server: FastAPI + Uvicorn `[standard]` + Jinja2 templates
- Config: PyYAML + python-dotenv; packaged `dot_env.example` / `config.yaml.example` seed live app-dir files copy-if-missing only
- Transfer deps: official `huggingface_hub` (or equivalent) for sub-threshold HTTP with Xet disabled; system `aria2c` and/or curl range requests and/or stabilized Xet for oversized shards
- Front-end: vendored Bootstrap **5.3.3** under `hf_pull/web/vendor/bootstrap/`; first-party `web/templates/`, `web/static/app.css`, `web/static/app.js`
- Deploy shape: localhost daemon on macOS LaunchAgent (`com.hf-pull.daemon`); foreground `daemon run` on macOS/Linux; Windows app-dir fallbacks only (daemon install refuses clearly off-macOS)
- App dir (macOS): `~/Library/Application Support/hf_pull/`; default URL `http://127.0.0.1:3066/`
- Brownfield — extend, do not replace: `hf_pull/cli.py`, `daemon.py`, `server.py`, `paths.py`, `logging_setup.py`, `web/`, existing pytest suite that mocks launchd

## Entry points
- CLI: `hf-pull`, `python -m hf_pull` — `--help`, `--version`, `--show-config` (show-config skips session logging)
- Daemon lifecycle: `hf-pull daemon install|uninstall|start|stop|restart|status|run`
  - Label `com.hf-pull.daemon`; plist `~/Library/LaunchAgents/com.hf-pull.daemon.plist`; domain `gui/$(id -u)`
  - ProgramArguments prefer `which hf-pull … daemon run`, else `python -m hf_pull daemon run`
  - Plist: `RunAtLoad`, `KeepAlive`; stdout/stderr → `<appdir>/logs/daemon.log`
- HTTP: `create_app()` in `hf_pull/server.py` — mounts `/static`, `/vendor`; Jinja pages for UI; JSON/simple command routes for model CRUD and status as slices land
- Operator config:
  - Secrets `.env`: `HF_TOKEN=` (https://huggingface.co/settings/tokens)
  - Knobs `config.yaml`: `host`, `port` (3066), `download.dest_dir`, `download.max_retries`, `download.chunk_bytes`; expect later: size threshold, hang timeout, rate limit

## Modules / stubs
- Infrastructure: `HubClient` (list files/sizes, resolve URLs, auth header), `HttpTransfer` (Xet-disabled Hub download), `LargeFileTransfer` (range curl in an isolated worker process; aria2c / stabilized Xet not implemented), `DownloadStore` (root + per-model folders, incomplete detection), `LaunchAgent` (existing daemon helpers), `VolumeInfo` (network vs local file system), `SessionLog` (existing logging_setup)
- Domain: `ModelRepo` (repo id + local folder), `RepoFile` (path, expected size, digest), `FileStatus` (complete / incomplete / missing), `WorkItem`, `PathPolicy` (threshold → HTTP vs large-file), `HangDetector` (size-growth window), `Verification` (size / optional hash)
- Application: `inventory_repo`, `reconcile_model`, `build_work_queue`, `select_transfer_path`, `transfer_one_file`, `watch_for_hang`, `verify_file`, `run_model_download`, `create_model`, `update_model`, `delete_model`, `verify_model`, `verify_results`, `list_models`, `get_model_detail`, `get_settings`, `update_settings`, `list_session_logs`
- User Interface: `ModelListPage` (table + Create form), `ModelDetailPage` (per-file path/progress/retries), `LogsPage` (session/daemon log tail), `SettingsPage` (operator knobs), `DaemonCli` (thin argparse → daemon module), `StatusPoller` (first-party JS polling backend status)

## Constraints
- Application stubs are modules of functions (no one-method use-case classes)
- Extend the existing `hf_pull` package only — no parallel app, no second HTTP stack, no React/Vite/etc.
- Browser renders status and sends commands; all orchestration, path selection, hang detection, retries, and verification run in Python
- One active file transfer globally (or at least per model) at a time; queue is strictly largest-first
- Loopback bind default (`127.0.0.1`); refuse non-loopback hosts in daemon run unless explicitly allowed later
- Seed rule: missing live `.env` / `config.yaml` ← byte copy of packaged examples; existing live files never overwritten
- Session logs under `<appdir>/logs/session-*.log`; print `Log file: …` on server start and exit; `daemon.log` does not replace session logs
- pytest must mock `launchctl` and never write real `~/Library/LaunchAgents` or real Application Support trees
- Front-end security: Bootstrap 5.3.3 vendored in-tree only; no Node toolchain; no CDN
- Prefer respectful Hub rate behavior; do not spam parallel Hub connections for the same shard

## Done criteria
- Given a Hub repo id, inventory + reconcile produces a largest-first queue of incomplete/missing files only
- Sub-threshold files complete via HTTP with Xet disabled; path choice visible in detail UI and logs
- Oversized files complete via a documented fallback; failure mode is isolated to that file
- Hang with no size growth for the configured interval triggers terminate + retry until success or `max_retries`
- Create adds a model row immediately and starts download; Update re-checks Hub and fetches only gaps; Delete removes the model folder after confirmation
- Model list Size column shows live on-disk GB and ` downloading` while active
- Model detail lists each file with size, chosen path, progress, retry counts
- Settings page edits download directory and all other knobs; token never echoed
- `HF_TOKEN` from env/app-dir `.env` (or Settings) unlocks gated/private repos
- `hf-pull daemon run` serves `http://127.0.0.1:3066/`; macOS install/start/stop/status work; non-macOS daemon install/start refuse clearly
- Session log path printed on start and exit of `daemon run`
- Automated tests cover inventory/reconcile/queue/path policy/hang logic with mocks; HTTP checks via FastAPI TestClient; no real LaunchAgents writes

## Layer map

| # | Layer | Path | Role |
|---|-------|------|------|
| 1 | Infrastructure | `hf_pull/infrastructure/`, plus reused `daemon.py`, `logging_setup.py`, `paths.py` | Hub, transfers, storage, daemon, config, logging |
| 2 | Domain | `hf_pull/domain/` | Types and rules independent of transport and UI |
| 3 | Application | `hf_pull/application/` | Orchestration as snake_case function modules |
| 4 | User Interface | `hf_pull/cli.py`, `hf_pull/server.py`, `hf_pull/web/` | CLI + FastAPI/Jinja + first-party JS |

Layer boundary: User Interface must not access persistence directly — go through
Application → Domain → Infrastructure.

## Stub-to-path conventions

| Stub | Path |
|------|------|
| HubClient | `hf_pull/infrastructure/hub_client.py` |
| HttpTransfer | `hf_pull/infrastructure/http_transfer.py` |
| LargeFileTransfer | `hf_pull/infrastructure/large_file_transfer.py` |
| DownloadStore | `hf_pull/infrastructure/download_store.py` |
| LaunchAgent | `hf_pull/daemon.py` |
| SessionLog | `hf_pull/logging_setup.py` |
| ModelRepo | `hf_pull/domain/model_repo.py` |
| RepoFile | `hf_pull/domain/repo_file.py` |
| FileStatus | `hf_pull/domain/file_status.py` |
| WorkItem | `hf_pull/domain/work_item.py` |
| PathPolicy | `hf_pull/domain/path_policy.py` |
| HangDetector | `hf_pull/domain/hang_detector.py` |
| VolumeInfo | `hf_pull/infrastructure/volume_info.py` |
| Verification | `hf_pull/domain/verification.py` |
| inventory_repo … get_model_detail | `hf_pull/application/<name>.py` (one module-level function each) |
| ModelListPage | `hf_pull/web/templates/model_list.html` |
| ModelDetailPage | `hf_pull/web/templates/model_detail.html` |
| SettingsPage | `hf_pull/web/templates/settings.html` |
| LogsPage | `hf_pull/web/templates/logs.html` |
| list_session_logs | `hf_pull/application/list_session_logs.py` |
| verify_model / verify_results | `hf_pull/application/verify_model.py`, `verify_results.py` |
| get_settings / update_settings | `hf_pull/application/get_settings.py`, `update_settings.py` |
| DaemonCli | `hf_pull/cli.py` |
| StatusPoller | `hf_pull/web/static/app.js` |
| Server | `hf_pull/server.py` |

## Ownership rules

- Extend existing stubs and modules; do not replace matching modules or invent a
  parallel package/app/HTTP stack.
- Keep file ownership narrow: one Application stub per module; feature slices
  own implementations under these paths.
- Application stubs are callables (`def …`), not one-method use-case classes.
- Scaffold establishes paths; later slices fill behavior.

## Quality gates

- Add meaningful tests for the slice under `tests/`.
- Run the real host suite in this worktree before claiming done. Prefer the
  project `.venv` when present (`./.venv/bin/python -m pytest`); otherwise
  `python -m pytest`.
- When the project configures mypy, run mypy too.
- Do not fake suite results. Layercake re-runs the suite before merge; red
  blocks integrate.
- pytest must mock `launchctl` and never write real LaunchAgents or real
  Application Support trees.
