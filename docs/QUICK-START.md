# Quick start

Get **hf-pull** running quickly.

Read [OPERATOR-GUIDE.md](OPERATOR-GUIDE.md) for config, logs, daemon, and day-2 operations.

## 1. Install

```bash
cd hf-pull
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Confirm:

```bash
hf-pull --version
```

## 2. Run the local server

Foreground (prints `Log file: …` on start and exit):

```bash
hf-pull daemon run
```

Open [http://127.0.0.1:3066/](http://127.0.0.1:3066/).

## 3. Optional: install as a LaunchAgent

```bash
hf-pull daemon install
hf-pull daemon status
```

## 4. Config

Open [http://127.0.0.1:3066/settings](http://127.0.0.1:3066/settings) to edit the download directory and other knobs in the UI.

If the app-dir `.env` or `config.yaml` does not exist, the app copies it from `dot_env.example` / `config.yaml.example`. First-run seeding never overwrites existing live files; the Settings page intentionally saves over them when you click Save.

Put `HF_TOKEN` in Settings (or the live `.env`) when gated or private Hub downloads need auth.
