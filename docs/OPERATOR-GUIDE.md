# Operator guide

How to install, run, and maintain **hf-pull**.

## Requirements

- Python 3.10+
- macOS for LaunchAgent daemon commands (Application Support app dir; Windows/Linux fallbacks exist for the app dir)

## Install

Editable install from the repo root:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Console command: `hf-pull`  
Python module: `python -m hf_pull`

## App directory

| Platform | Path |
| --- | --- |
| macOS | `~/Library/Application Support/hf_pull/` |
| Windows | `%APPDATA%\hf_pull\` |
| Linux | `${XDG_CONFIG_HOME:-~/.config}/hf_pull/` |

On first run the app creates this directory. If a live file is missing, it is
copied from the packaged example (nothing else is written):

| Example in package | Live file in app dir | Role |
| --- | --- | --- |
| `dot_env.example` | `.env` | Secrets |
| `config.yaml.example` | `config.yaml` | Tunable knobs |

If the live file already exists, it is left alone. Use `hf-pull --show-config` to print the app dir path (no session log for this flag).

## Local server

Default bind: `127.0.0.1:3066` (from `config.yaml`). URL: [http://127.0.0.1:3066/](http://127.0.0.1:3066/).

The process refuses non-loopback `host` values unless you change policy in code; keep `127.0.0.1` for normal use.

```bash
hf-pull daemon run
```

## Settings UI

Open [http://127.0.0.1:3066/settings](http://127.0.0.1:3066/settings) (or use the Settings link from the model list).

Editable knobs:

- Download directory (`download.dest_dir`; empty → `<appdir>/downloads`)
- Max retries, chunk bytes, size threshold, hang timeout
- Host / port (apply on next `daemon run` / restart)
- `HF_TOKEN` (stored in app-dir `.env`; never shown back in the page)

Saving overwrites the live `config.yaml` (and updates `.env` when you set or clear the token). Process-environment `HF_TOKEN` still wins over the file when set.

## Model actions

Each row in the model library has these buttons:

| # | Button | What it does |
| --- | --- | --- |
| 1 | Open | Shows the model's files, progress, and Verify results in a modal |
| 2 | Update | Re-checks the Hub and downloads only missing, incomplete, or failed files |
| 3 | Verify | Hashes every local file and compares it with the Hub (asks first) |
| 4 | Cancel | Shown instead of Update / Verify / Delete while a download or Verify runs |
| 5 | Delete | Removes the model folder after a browser confirm |

Verify:

- Saves the Hub's SHA-256 for every large (LFS) file to
  `.hf_pull_sha256sums.txt` in the model folder. From that folder,
  `shasum -a 256 -c .hf_pull_sha256sums.txt` checks the same files without
  hf-pull.
- Small Git files have no SHA-256 on the Hub; they are checked against their
  Git blob hash instead.
- Results are kept in `.hf_pull_verify.json`. Files that passed before and
  still have the same size and modified time are skipped, so a second Verify
  only hashes new or changed files.
- Reads one file at a time on a network drive (AFP, SMB, NFS) and two at a
  time on a local disk.
- Failed files are left on disk and marked; the next Update downloads them
  again. A daemon restart during Verify shows `verify interrupted`; finished
  results are kept.

Cancel stops a download or Verify within about a second. A cancelled
download keeps its partial file for the next Update; a cancelled Verify keeps
every result it already finished.

## Daemon (LaunchAgent)

macOS user LaunchAgent only (not a system LaunchDaemon).

| Item | Value |
| --- | --- |
| Label | `com.hf-pull.daemon` |
| Plist | `~/Library/LaunchAgents/com.hf-pull.daemon.plist` |
| Domain | `gui/$(id -u)` |
| Program | `hf-pull daemon run` (falls back to `python -m hf_pull daemon run`) |

```bash
hf-pull daemon install
hf-pull daemon uninstall
hf-pull daemon start
hf-pull daemon stop
hf-pull daemon restart
hf-pull daemon status
```

`install` writes the plist with `RunAtLoad` and `KeepAlive`, and loads it via `launchctl`. `stop` boots the job out so KeepAlive does not immediately respawn it.

## Front-end security policy

- No Node, npm, yarn, pnpm, or JS bundlers
- No CDN-loaded JS/CSS
- Vendored **Bootstrap 5.3.3** only (`hf_pull/web/vendor/bootstrap/`)
- All other UI is first-party HTML, CSS, and local JS

## Logs

| # | Kind | Path | Notes |
| --- | --- | --- | --- |
| 1 | Session | `<appdir>/logs/session-<UTC>-<id>.log` | Per-process run (`daemon run` and other CLI actions that set up logging) |
| 2 | Daemon capture | `<appdir>/logs/daemon.log` | LaunchAgent stdout/stderr; does not replace session logs |

The CLI prints `Log file: …` when a normal run **starts** and when it **exits**. Use that path for debugging.

While `daemon run` is in the foreground, Create / Update / Delete and each
file transfer also print INFO lines to stderr (and DEBUG to the session log),
including:

- create/update claimed, thread started, thread finished / failed
- inventory start/complete (file count + bytes)
- reconcile counts (complete / incomplete / missing)
- download queue ready, each file begin/complete/fail, run inactive
- download cancelled by operator
- verify starting (files, files to hash, skipped, workers), each file result,
  verify finished (counts and elapsed seconds)

If a background download dies, look for `download thread failed` or
`download queue resolution failed` in the session log / terminal.

Operator UI: open [http://127.0.0.1:3066/logs](http://127.0.0.1:3066/logs)
(or the **Logs** nav item) to pick a `session-*.log` / `daemon.log` and
refresh the last N lines (default 200, max 2000).

## CLI

```bash
hf-pull --help
hf-pull --version
hf-pull --show-config
hf-pull daemon --help
```

## Notes symlink (optional)

If `OBSIDIAN_MAIN_VAULT` is set and that directory exists, the scaffold may create:

`notes` → `$OBSIDIAN_MAIN_VAULT/hf-pull`

`notes` is gitignored.

## Troubleshooting

- Missing config: delete or rename only if you intend to re-seed from examples.
- Check the printed session log path after a failed run.
- Daemon commands refuse clearly on non-macOS.
- If `daemon start` says not installed, run `hf-pull daemon install` first.
