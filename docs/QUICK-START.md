# Quick start

Get **hf-pull** running and download your first model.

Read [OPERATOR-GUIDE.md](OPERATOR-GUIDE.md) for configuration, logs, the
daemon, and troubleshooting.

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

## 2. Start the server

Choose one.

Run it in a terminal. It prints `Log file: …` on start and exit:

```bash
hf-pull daemon run
```

Or install it as a macOS LaunchAgent so it keeps running after logout and
reboot:

```bash
hf-pull daemon install
hf-pull daemon status
```

Open [http://127.0.0.1:3066/](http://127.0.0.1:3066/).

## 3. Set the download folder and token

Open [http://127.0.0.1:3066/settings](http://127.0.0.1:3066/settings).

1. Set **Download directory**. Leave it empty to use
   `~/Library/Application Support/hf_pull/downloads`. A network drive such as
   `/Volumes/Public/local-llm-models` works.
2. Set **Hugging Face token** if you need gated or private repos.
3. Click **Save settings**.

If you changed the host or port, run `hf-pull daemon restart`.

If the download folder is on a network drive and Create shows a
**Storage error**, macOS is blocking the daemon. See
[Troubleshooting](OPERATOR-GUIDE.md#troubleshooting).

## 4. Download a model

1. On the model list, click **Create**.
2. Enter a repo ID, for example `org/model`, and click **Create**.
3. The row appears with its Size growing and `downloading` after it.
4. Click **Open** to see each file's progress.

To stop a download, click **Cancel** on the row. To continue later, click
**Update**. It only downloads what is missing or incomplete.

## 5. Verify the download

1. Click **Verify** on the row. The confirm box shows the file count, size,
   and a worst-case time.
2. Click **Verify** in the box.
3. The row shows progress, for example
   `verifying 0.438 % (2.238 GB / 510.311 GB)`.
4. When the row says `verified`, every file matched the Hub.

If the row says `N failed` or `N missing`, click **Update**, then **Verify**
again. You can cancel a Verify at any time; the next Verify skips the files
already checked.
