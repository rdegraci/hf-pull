# hf-pull

focused localhost tool whose sole purpose is reliable acquisition of large files

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Usage

```bash
hf-pull --help
hf-pull --version
hf-pull --show-config
python -m hf_pull --help
```

### Local server

UI / API: [http://127.0.0.1:3066/](http://127.0.0.1:3066/)

```bash
hf-pull daemon run
hf-pull daemon install|uninstall|start|stop|restart|status
```

LaunchAgent label: `com.hf-pull.daemon`  
Plist: `~/Library/LaunchAgents/com.hf-pull.daemon.plist`

Foreground `daemon run` binds the configured loopback host (default
`127.0.0.1:3066`), refuses non-loopback binds, and prints `Log file: …` for the
session log on start and exit.

## Model library UI

Open the list page, enter a Hub repo ID (for example `org/model`), and Create.
The row appears immediately and download starts in the background. Open a model
for per-file path, size, status, transfer path, progress, and retries. Update
re-inventories the Hub and fetches only incomplete or missing files. Delete
asks for confirmation, then removes the model folder and library row.

Live Size values come from `/api/status` (first-party `app.js` polling). Idle
rows show on-disk GB; active rows append ` downloading`.

After a server or browser restart, reopen the UI and choose Update on a model
to resume gaps against the durable library under `download.dest_dir`.

## Oversized shards (curl range fallback)

Files at or above the configured size threshold use the large-file path
(documented fallback: stabilized Xet, aria2c, or HTTP range-request curl). Treat
Hub resolve/CDN URLs as ordinary large-file endpoints. Keep `curl` available on
`PATH` when that fallback is selected. Failures stay isolated to that file;
Update retries gaps later.

## Configuration

User state lives under the platform app directory (on macOS:
`~/Library/Application Support/hf_pull/`).

First run copies (never overwrites live files):

- `dot_env.example` → app dir `.env` (secrets; set `HF_TOKEN=` for gated/private repos)
- `config.yaml.example` → app dir `config.yaml` (host, port, download knobs)

Key knobs in `config.yaml`:

- `host` / `port` — default `127.0.0.1` / `3066` (loopback only)
- `download.dest_dir` — empty → `<appdir>/downloads`
- `download.max_retries`, `download.chunk_bytes`
- `download.size_threshold_bytes`, `download.hang_timeout_seconds`, `download.hash_verify`

## Front-end security policy

- No Node, npm, yarn, pnpm, or JS bundlers
- No CDN-loaded JS/CSS
- Only third-party browser library: **Bootstrap 5.3.3** (vendored under `hf_pull/web/vendor/bootstrap/`)
- All other UI code is first-party HTML, CSS, and local JS in this repo
- Create / Update / Delete are POST-only; cross-origin state-changing browser requests are rejected

## Documentation

- [Quick start](docs/QUICK-START.md)
- [Operator guide](docs/OPERATOR-GUIDE.md)

## Logs

Each normal run (including `daemon run`) writes
`<appdir>/logs/session-*.log` and prints `Log file: …` on start and exit.
LaunchAgent stdout/stderr also go to `<appdir>/logs/daemon.log`.

## Development

```bash
pytest
```
