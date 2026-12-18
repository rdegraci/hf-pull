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

If the app-dir `.env` or `config.yaml` does not exist, the app copies it from `dot_env.example` / `config.yaml.example`. Existing live files are never overwritten. Edit the live files — not the examples in the repo.

Put `HF_TOKEN` in the live `.env` when gated or private Hub downloads need auth.
