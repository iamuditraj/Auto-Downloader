# Auto Downloader

Automated tool to extract direct download URLs with **nodriver** and download files sequentially using **aria2c**.

---

## Features

* **Cloudflare Bypass Extraction**: Uses `nodriver` (real Chrome via CDP) to resolve intermediate pages and capture direct download redirects.
* **Resumable Single-Stream Downloads**: Runs `aria2c` directly per file (`--split=1`, `--max-connection-per-server=1`, `--continue=true`) with a clean single-line progress readout (`[index/total] filename`) and automatic filename preservation from URL fragments.
* **Automatic Retries**: Retries extraction + download up to `MAX_FILE_RETRIES` (default `3`) per file, preserving partial `.aria2` files so retries with fresh tokens resume cleanly.
* **Pause & Resume**: Tracks progress in `progress.json` across sessions; type `p` + Enter at any time to stop after the current file finishes.
* **Session Logging**: Writes timestamped logs for download sessions to `logs/`.

---

## Project Structure

```text
Auto Downloader/
├── main.py                 # Entry point, CLI flags, retry loop, pause listener
├── extractor.py            # nodriver browser lifecycle & download URL extraction
├── downloader.py           # Direct aria2c subprocess runner
├── progress_state.py       # progress.json persistence
├── logger.py               # Session logger setup and log() helper
├── requirements.txt        # Python dependencies (nodriver)
├── links/
│   ├── links.txt           # Target URLs (gitignored)
│   └── links.txt.example   # Example URL template
├── downloads/              # Downloaded files (gitignored)
└── logs/                   # Session log files (gitignored)
```

---

## Getting Started

### 1. Prerequisites

* **Python 3.10+**
* **Google Chrome** (or Chromium) installed for `nodriver`
* **aria2c** installed and available in your system `PATH` ([aria2](https://aria2.github.io/))

### 2. Installation

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

### 3. Usage

1. Copy `links/links.txt.example` to `links/links.txt` and paste your target URLs, one per line.
2. Run the downloader:

```bash
python main.py
```

* While running, type `p` (or `pause`) and press **Enter** to pause cleanly after the current file completes, or press **Ctrl+C** to stop immediately (Chrome and `aria2c` are terminated cleanly, and partial `.aria2` files are kept for resume).

#### CLI Flags

* `--status`: Show total, completed, failed, and remaining link counts without creating a log file.
  ```bash
  python main.py --status
  ```
* `--reset`: Delete `progress.json` to start fresh.
  ```bash
  python main.py --reset
  ```

---

## Configuration

* `main.py`: `MAX_FILE_RETRIES` (default `3`)
* `downloader.py`: `OUTPUT_DIR` (default `downloads/`), `USER_AGENT`, `REFERER`, and `aria2c` flags (`--timeout=45`, `--connect-timeout=15`, `--lowest-speed-limit=1K`, `--max-connection-per-server=1`, `--split=1`, `--console-log-level=error`, `--summary-interval=0`, `--download-result=hide`).

---

## Logging

Each download run creates a timestamped log file in `logs/` (e.g., `logs_2026-12-04_14-30-00.txt`). Running with `--status` or `--reset` does not create a log file.
