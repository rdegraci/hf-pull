# Operator guide

How to install, run, and maintain **hf-pull**.

## Requirements

- Python 3.10+
- macOS for the LaunchAgent daemon commands (the app directory also has
  Windows and Linux locations)
- `curl` on `PATH` for files at or above the size threshold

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

| # | Platform | Path |
| --- | --- | --- |
| 1 | macOS | `~/Library/Application Support/hf_pull/` |
| 2 | Windows | `%APPDATA%\hf_pull\` |
| 3 | Linux | `${XDG_CONFIG_HOME:-~/.config}/hf_pull/` |

On first run the app creates this directory. If a live file is missing, it is
copied from the packaged example (nothing else is written):

| # | Example in package | Live file in app dir | Role |
| --- | --- | --- | --- |
| 1 | `dot_env.example` | `.env` | Secrets |
| 2 | `config.yaml.example` | `config.yaml` | Tunable knobs |

If the live file already exists, it is left alone. Use `hf-pull --show-config`
to print the app dir path (no session log for this flag).

## Local server

Default bind: `127.0.0.1:3066` (from `config.yaml`). URL:
[http://127.0.0.1:3066/](http://127.0.0.1:3066/).

The process refuses non-loopback `host` values; keep `127.0.0.1`.

```bash
hf-pull daemon run
```

| # | Page | URL |
| --- | --- | --- |
| 1 | Model list | `/` |
| 2 | Settings | `/settings` |
| 3 | Logs | `/logs` |
| 4 | Status JSON (polled by the UI) | `/api/status` |

## Settings UI

Open [http://127.0.0.1:3066/settings](http://127.0.0.1:3066/settings) (or the
Settings link on the model list).

| # | Field | Config key | Default |
| --- | --- | --- | --- |
| 1 | Download directory | `download.dest_dir` | empty, meaning `<appdir>/downloads` |
| 2 | Max retries | `download.max_retries` | `5` |
| 3 | Chunk bytes | `download.chunk_bytes` | `8388608` |
| 4 | Size threshold (bytes) | `download.size_threshold_bytes` | `48318382080` (45 GiB) |
| 5 | Hang timeout (seconds) | `download.hang_timeout_seconds` | `120` |
| 6 | Hugging Face token | `HF_TOKEN` in `.env` | empty |
| 7 | Host / Port | `host` / `port` | `127.0.0.1` / `3066` |

**Save settings** overwrites the live `config.yaml`, and updates `.env` when
you set or clear the token. The token is never shown back in the page. A
process environment `HF_TOKEN` wins over the file. Host and port apply after
`hf-pull daemon restart`.

The old `download.hash_verify` setting was removed; Verify replaces it. An
existing `config.yaml` that still has the key loads without error, and the key
is ignored.

## Model actions

Each row in the model list has these buttons:

| # | Button | What it does |
| --- | --- | --- |
| 1 | Open | Shows each file's size, status, transfer path, progress, retries, and Verify result in a modal |
| 2 | Update | Re-checks the Hub and downloads only missing, incomplete, or failed files |
| 3 | Verify | Hashes every local file and compares it with the Hub, after a confirm box |
| 4 | Cancel | Shown instead of Update, Verify, and Delete while a download is running or queued, or a Verify runs |
| 5 | Delete | Removes the model folder and row after a browser confirm |

### Create

**Create** opens a form for the Hub repo ID (for example `org/model`). The row
appears at once and the download runs in the background. Creating a model
that is already in the list works like Update and resumes from what is on
disk.

The optional **Only these files** field limits the model to matching Hub
files, for example one quantization of a GGUF repo. Separate patterns with
commas. A word without `*` or `?` matches any file path that contains it,
so `Q8_0` selects `Model-Q8_0.gguf` and every file in a `Q8_0/` folder.
Matching ignores case, and `*` also matches `/`. Add `*.json` or `*.md` if
you want the config and README too. Update, Verify, and the detail view
use the same patterns, and the model row shows them as `Only: …`. Leave
the field empty for the whole repo. Creating the model again replaces its
patterns; files already on disk that no longer match are left in place.

### Downloads

- Only one model downloads at a time. A Create or Update for another model
  waits with `queued` after its size and starts automatically, in the order
  they were added. Cancel removes a queued model from the line before it
  starts. Verify does not wait for the line.
- Each file is retried up to `max_retries` times.
- A transfer whose file stops growing for `hang_timeout_seconds` is stopped
  and retried.
- Files below the size threshold use Hub HTTP downloads. Files at or above
  it use an HTTP range-request `curl` transfer. A failure affects only that
  file; Update retries it later.
- Each `curl` transfer runs in its own worker process, with the same hang
  detection, retries, and Cancel as HTTP downloads. Its partial file is
  `<file>.part.part` in the model folder.
- Resuming a `curl` transfer downloads the rest of the file into a temporary
  `<file>.part.part.range-*.chunk` file, checks the server's byte range, then
  appends it to the partial file. The resumed part is therefore written to
  disk twice. A leftover chunk from a stopped attempt is deleted when the
  next attempt starts.
- During a download the Size column shows the on-disk size followed by
  `downloading`.
- Update compares local file sizes with the Hub. It does not hash files; use
  Verify for that.

### Verify

1. Click **Verify** on the row. The confirm box shows the file count, total
   size, and a worst-case time. The time assumes 15 MB/s on a network drive
   (measured on an AFP NAS) and 1000 MB/s on a local disk.
2. Click **Verify** in the box.
3. The Size column shows progress as
   `verifying 1.234 % (6.298 GB / 510.311 GB)`. The percent has three decimals
   and is rounded down. Both byte numbers use the same unit (GB, MB, or KB,
   chosen from the total). The page refreshes every 2 seconds.
4. **Open** shows each file as `waiting`, `verifying N % (…)`, or its result.

When the run ends, the row label shows the result:

| # | Label | Meaning | What to do |
| --- | --- | --- | --- |
| 1 | `verified` | Every file matched the Hub | Nothing |
| 2 | `N failed` | N files have the wrong size or hash | Update re-downloads them, then Verify again |
| 3 | `N missing` | N files are not on disk | Update downloads them |
| 4 | `verified (N not checked)` | No mismatch, but N files could not be read or had no Hub hash | Verify again; Open shows which files |
| 5 | `verify cancelled` | Cancel was pressed | Verify again to continue |
| 6 | `verify interrupted` | The daemon restarted during the run | Verify again to continue |
| 7 | `verify error` | The run failed | Check the log |

Details:

- Verify compares against the Hub's current `main` revision.
- It saves the Hub SHA-256 of every large (LFS) file to
  `.hf_pull_sha256sums.txt` in the model folder. From that folder,
  `shasum -a 256 -c .hf_pull_sha256sums.txt` checks the same files without
  hf-pull.
- Small Git files have no SHA-256 on the Hub. They are checked against their
  Git blob hash.
- A file whose size does not match is marked failed without being hashed.
- Results are saved to `.hf_pull_verify.json` after every file. Files that
  passed before and still have the same size and modified time are skipped,
  so a second Verify only hashes new or changed files.
- Files are checked in alphabetical order. Verify reads one file at a time on
  a network drive (AFP, SMB, NFS) and two at a time on a local disk.
- Failed files stay on disk and are marked. The next Update deletes and
  re-downloads them.
- While Verify runs, Update, Delete, and a second Verify are refused for that
  model.
- Neither metadata file counts toward the model size.

Leave the Mac awake during a long Verify. Idle sleep set to never is enough,
but closing a laptop lid sleeps the Mac and pauses the run.

### Cancel

Cancel stops a download or Verify within about a second.

- A cancelled download keeps its partial file. The next Update continues it.
  A cancelled transfer is not retried.
- A cancelled Verify keeps every result it already finished. The next Verify
  skips those files.
- A queued download is removed from the line without downloading anything.
- If nothing is running, Cancel shows a **Nothing to cancel** message.

## Daemon (LaunchAgent)

macOS user LaunchAgent only (not a system LaunchDaemon).

| # | Item | Value |
| --- | --- | --- |
| 1 | Label | `com.hf-pull.daemon` |
| 2 | Plist | `~/Library/LaunchAgents/com.hf-pull.daemon.plist` |
| 3 | Domain | `gui/$(id -u)` |
| 4 | Program | `hf-pull daemon run` (falls back to `python -m hf_pull daemon run`) |
| 5 | Output | `<appdir>/logs/daemon.log` |

```bash
hf-pull daemon install
hf-pull daemon uninstall
hf-pull daemon start
hf-pull daemon stop
hf-pull daemon restart
hf-pull daemon status
```

`install` writes the plist with `RunAtLoad` and `KeepAlive`, and loads it via
`launchctl`. `stop` boots the job out so KeepAlive does not immediately
respawn it. Run `hf-pull daemon restart` after code or config changes.

`stop` and `restart` refuse while any model is downloading, queued, or
verifying, and list those models. Cancel them in the UI first, or pass
`--force` to stop anyway.

A restart stops any running download or Verify and empties the download
line. Downloads, including queued ones, resume on the next Update; Verify shows `verify interrupted` and resumes on the next Verify.

## Front-end security policy

- No Node, npm, yarn, pnpm, or JavaScript bundlers
- No CDN-loaded JavaScript or CSS
- Vendored **Bootstrap 5.3.3** only (`hf_pull/web/vendor/bootstrap/`)
- All other UI is first-party HTML, CSS, and local JavaScript
- State-changing actions are POST-only; cross-origin POSTs are rejected

## Logs

| # | Kind | Path | Notes |
| --- | --- | --- | --- |
| 1 | Session | `<appdir>/logs/session-<UTC>-<id>.log` | Per-process run (`daemon run` and other CLI actions that set up logging) |
| 2 | Daemon capture | `<appdir>/logs/daemon.log` | LaunchAgent stdout/stderr; does not replace session logs |

The CLI prints `Log file: …` when a normal run **starts** and when it
**exits**.

Create, Update, Verify, Delete, and each file transfer write INFO lines to
stderr (captured in `daemon.log` under the LaunchAgent) and DEBUG lines to
the session log. Every line has a timestamp. The UI's status refreshes
(`GET /api/status`, every 2 seconds) are not logged. Each daemon start begins
a new session log, so a run that spans a restart is split across two files;
`daemon.log` keeps everything. Lines include:

- create/update claimed, thread started, thread finished / failed
- inventory start/complete (file count and bytes)
- reconcile counts (complete / incomplete / missing)
- download queue ready, each file begin/complete/fail, run inactive
- `download queued … position=N`, `download slot acquired`, `download slot
  released`, and `download cancelled while queued`
- `download cancelled` and `transfer cancelled` after Cancel
- `verify starting` (files, files to hash, skipped, bytes, workers, sums file)
- `verify file … result=…` for every file
- `verify progress …` and `download progress …` once a minute while a file
  is being hashed or downloaded, with the file, percent, bytes done, and
  speed, for example
  `percent=1.234 done=6.298 GB / 510.311 GB rate=19.0 MB/s`
- `verify finished … state=… verified=… failed=… missing=… unchecked=…
  elapsed_s=…`
- `verify stalled … file=… no progress for 120 s` (WARNING) when Verify reads
  no bytes for two minutes, usually because the drive dropped; `verify
  resumed …` follows if reading starts again
- `download folder unavailable: …` (WARNING) once when the download folder's
  drive goes missing, and `download folder available again: …` once when it
  comes back

A fully successful Verify ends with
`state=done … failed=0 missing=0 unchecked=0`.

To follow a Verify from a terminal:

```bash
tail -f ~/Library/Application\ Support/hf_pull/logs/daemon.log | grep verify
```

If a background download dies, look for `download thread failed` or
`download queue resolution failed`.

The [Logs page](http://127.0.0.1:3066/logs) (or the **Logs** nav item) lets
you pick a `session-*.log` or `daemon.log` and refresh the last N lines
(default 200, max 2000).

## CLI

```bash
hf-pull --help
hf-pull --version
hf-pull --show-config
hf-pull daemon --help
```

## Notes symlink (optional)

If `OBSIDIAN_MAIN_VAULT` is set and that directory exists, the scaffold may
create:

`notes` → `$OBSIDIAN_MAIN_VAULT/hf-pull`

`notes` is gitignored.

## Troubleshooting

### Storage error on a network drive (macOS)

Symptom: Create or Update shows a **Storage error** modal, and the log shows
`PermissionError: [Errno 1] Operation not permitted` under the download
folder on `/Volumes/…`.

Cause: macOS privacy controls (TCC) deny the daemon's Python access to
network volumes. The LaunchAgent runs the Python interpreter directly, so
there is no prompt. Full Disk Access does not override a saved deny, and
System Settings may not show a Network Volumes entry to switch on.

Fix:

1. Reset the network-volume decisions. This also clears the setting for
   other apps, and they will ask again:

   ```bash
   tccutil reset SystemPolicyNetworkVolumes
   ```

2. Restart the daemon: `hf-pull daemon restart`.
3. Click Create or Update again. If macOS asks, allow access.

### Download folder not available (drive disconnected)

Symptom: the library page shows **Download folder not available** and asks
you to reconnect the drive. `GET /api/status` returns HTTP 503 with an
`error` field. `daemon.log` has one `download folder unavailable` warning.
A Verify that was running may end with `state=error` and some files
`unchecked`, or log `verify stalled` first.

Cause: the volume under `/Volumes/<name>` that holds the download folder is
not mounted, for example after a network drive or Wi-Fi drop. hf-pull never
creates folders under an unmounted `/Volumes/<name>`, so nothing is written
to the internal disk by mistake.

Fix:

1. Reconnect the drive in Finder (Go → Connect to Server).
2. Reload the page. `daemon.log` logs `download folder available again`.
3. Click Verify or Update again. Verify skips files that already passed and
   checks the rest; downloads resume from their partial files.

Cancel still works while the drive is missing. Settings and Logs pages stay
available, so you can point the download folder somewhere else.

### Other problems

- Missing config: delete or rename a live file only if you want it re-seeded
  from the example.
- Check the printed session log path after a failed run.
- Daemon commands refuse clearly on non-macOS.
- If `daemon start` says not installed, run `hf-pull daemon install` first.
- If a row still shows Cancel after a run ended, refresh the page. The row
  normally switches back to Update, Verify, and Delete by itself.
