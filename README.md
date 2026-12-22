# hf-pull

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![Platform macOS](https://img.shields.io/badge/platform-macOS-lightgrey)
![FastAPI](https://img.shields.io/badge/server-FastAPI-009688)
![License MIT](https://img.shields.io/badge/license-MIT-green)

A localhost tool for downloading large Hugging Face Hub models reliably and
checking that every file on disk matches the Hub.

hf-pull runs as a small web server on `127.0.0.1:3066`. You add a repo ID such
as `deepseek-ai/DeepSeek-V4.1-Flash-1017`, and it downloads the files in the
background with retries, hang detection, and resume. Verify hashes every local
file and compares it with the Hub's SHA-256 or Git hash.

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Using the web UI](#using-the-web-ui)
- [Verify](#verify)
- [Configuration](#configuration)
- [Running as a LaunchAgent](#running-as-a-launchagent)
- [Logs](#logs)
- [Front-end security policy](#front-end-security-policy)
- [Development](#development)
- [Documentation](#documentation)
- [License](#license)

## Features

- **Background downloads** with per-file retries and a hang timeout.
- **One model at a time**: other models wait as `queued` and start in the
  order they were added.
- **Resume**: Update re-checks the Hub and downloads only missing,
  incomplete, or failed files.
- **Oversized files** (at or above about 45 GB) use an HTTP range-request
  `curl` path, isolated per file.
- **Verify**: hashes every file and compares it with the Hub. Results are
  saved, so a second Verify only hashes new or changed files.
- **Cancel** a running download or Verify within about a second.
- **Live progress** in the model list, for example
  `verifying 1.234 % (6.298 GB / 510.311 GB)`.
- **Network drives** (AFP, SMB, NFS) work as the download folder.
- **Loopback only**: the server refuses to bind to anything other than
  `127.0.0.1`.

## Requirements

- Python 3.10 or newer
- macOS for the LaunchAgent commands (the server itself also runs on Linux
  and Windows)
- `curl` on `PATH` for files at or above the size threshold
- A Hugging Face token for gated or private repos

## Installation

```bash
git clone <this-repo> hf-pull
cd hf-pull
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
hf-pull --version
```

## Quick start

```bash
hf-pull daemon run
```

Open [http://127.0.0.1:3066/](http://127.0.0.1:3066/), click **Create**, enter
a repo ID, and click **Create** in the form. The row appears at once and the
download starts in the background.

To keep it running after logout or reboot, install the LaunchAgent:

```bash
hf-pull daemon install
hf-pull daemon status
```

See [docs/QUICK-START.md](docs/QUICK-START.md) for a step-by-step guide.

## Using the web UI

Each row in the model list has these buttons:

| # | Button | What it does |
|---|--------|--------------|
| 1 | Open | Shows each file's size, status, transfer path, progress, retries, and Verify result |
| 2 | Update | Re-checks the Hub and downloads only missing, incomplete, or failed files |
| 3 | Verify | Hashes every local file and compares it with the Hub, after a confirm box |
| 4 | Cancel | Replaces Update, Verify, and Delete while a download is running or queued, or a Verify runs |
| 5 | Delete | Removes the model folder and row after a browser confirm |

Clicking **Create** for a model that is already in the list works like
Update: it resumes from what is on disk.

To download only part of a repo, such as one GGUF quantization, fill in
**Only these files** in the Create form, for example `Q8_0` or
`Q8_0, *.json`. See the [operator guide](docs/OPERATOR-GUIDE.md#create).

The Size column updates every 2 seconds. It shows the on-disk size, adds
`downloading` during a download, `queued` while waiting for another model, and shows the Verify percent and bytes during
a Verify.

## Verify

1. Click **Verify** on a row. The confirm box shows the file count, total
   size, and a worst-case time (it assumes 15 MB/s on a network drive and
   1000 MB/s on a local disk).
2. Click **Verify** in the confirm box. The row shows `verifying 0.438 % (2.238 GB / 510.311 GB)`.
3. When it ends, the row label tells you the result:

| # | Label | Meaning |
|---|-------|---------|
| 1 | `verified` | Every file matched the Hub |
| 2 | `N failed` | N files have the wrong size or hash; Update re-downloads them |
| 3 | `N missing` | N files are not on disk; Update downloads them |
| 4 | `verified (N not checked)` | No mismatch, but N files could not be read or had no Hub hash |
| 5 | `verify cancelled` | Cancel was pressed; Verify again to continue |
| 6 | `verify interrupted` | The daemon restarted during the run; Verify again to continue |
| 7 | `verify error` | The run failed; see the log |

Verify writes two files into the model folder:

- `.hf_pull_sha256sums.txt` lists the Hub SHA-256 of every large (LFS) file.
  `shasum -a 256 -c .hf_pull_sha256sums.txt` checks them without hf-pull.
- `.hf_pull_verify.json` holds the result for every file. Small Git files
  are checked against their Git blob hash.

Verify reads one file at a time on a network drive and two on a local disk.

## Configuration

Settings live in the app directory, which on macOS is
`~/Library/Application Support/hf_pull/`. On first run, hf-pull copies
`config.yaml.example` to `config.yaml` and `dot_env.example` to `.env`. It
never overwrites existing files. You can edit both from the
[Settings page](http://127.0.0.1:3066/settings).

| # | Key | Default | Meaning |
|---|-----|---------|---------|
| 1 | `host` / `port` | `127.0.0.1` / `3066` | Server bind (loopback only) |
| 2 | `download.dest_dir` | `<appdir>/downloads` | Download folder (may be a network drive) |
| 3 | `download.max_retries` | `5` | Attempts per file |
| 4 | `download.chunk_bytes` | `8388608` | Read and write chunk size |
| 5 | `download.size_threshold_bytes` | `48318382080` | Files at or above this use the `curl` range path |
| 6 | `download.hang_timeout_seconds` | `120` | Seconds without growth before a transfer is restarted |
| 7 | `HF_TOKEN` (in `.env`) | empty | Token for gated or private repos |

A process environment `HF_TOKEN` takes priority over the one in `.env`.

## Running as a LaunchAgent

```bash
hf-pull daemon install     # write the plist and load it
hf-pull daemon restart     # reload after code or config changes
hf-pull daemon status
hf-pull daemon stop
hf-pull daemon uninstall
```

- Label: `com.hf-pull.daemon`
- Plist: `~/Library/LaunchAgents/com.hf-pull.daemon.plist`

If the download folder is on a network drive, macOS may block the daemon's
Python from writing there. See
[Troubleshooting](docs/OPERATOR-GUIDE.md#troubleshooting).

## Logs

| # | Log | Path |
|---|-----|------|
| 1 | Session | `<appdir>/logs/session-<UTC>-<id>.log` |
| 2 | LaunchAgent output | `<appdir>/logs/daemon.log` |

The [Logs page](http://127.0.0.1:3066/logs) shows the last lines of any log.

## Front-end security policy

- No Node, npm, yarn, pnpm, or JavaScript bundlers
- No CDN-loaded JavaScript or CSS
- The only third-party browser library is **Bootstrap 5.3.3**, vendored under
  `hf_pull/web/vendor/bootstrap/`
- All other UI code is first-party HTML, CSS, and JavaScript in this repo
- State-changing actions are POST-only, and cross-origin POSTs are rejected

## Development

```bash
pip install -e ".[dev]"
pytest
```

The JavaScript tests run through macOS `jsc` from inside `pytest`.

```text
hf_pull/
  domain/          rules with no I/O (path policy, digests, file status)
  application/     use cases (create, update, verify, delete, list, settings)
  infrastructure/  Hub client, download store, transfers, volume detection
  web/             Jinja templates, app.js, vendored Bootstrap
  server.py        FastAPI routes
  cli.py           hf-pull command
tests/
docs/
```

## Documentation

- [Quick start](docs/QUICK-START.md)
- [Operator guide](docs/OPERATOR-GUIDE.md)

## License

MIT. See [LICENSE](LICENSE). Copyright 2026 Rodney Degracia.

Bootstrap 5.3.3 is vendored under its own MIT license in
`hf_pull/web/vendor/bootstrap/LICENSE`.
