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

## Front-end security policy

- No Node, npm, yarn, pnpm, or JS bundlers
- No CDN-loaded JS/CSS
- Only third-party browser library: **Bootstrap 5.3.3** (vendored under `hf_pull/web/vendor/bootstrap/`)
- All other UI code is first-party HTML, CSS, and local JS in this repo

## Documentation

- [Quick start](docs/QUICK-START.md)
- [Operator guide](docs/OPERATOR-GUIDE.md)

## App dir and config

User state lives under the platform app directory (on macOS:
`~/Library/Application Support/hf_pull/`).

First run copies:

- `dot_env.example` → app dir `.env` (secrets)
- `config.yaml.example` → app dir `config.yaml` (knobs)

## Logs

Each normal run (including `daemon run`) writes
`<appdir>/logs/session-*.log` and prints `Log file: …` on start and exit.
LaunchAgent stdout/stderr also go to `<appdir>/logs/daemon.log`.

## Development

```bash
pytest
```
