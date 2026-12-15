# Auto Downloader

Automated tool to extract direct download URLs with **nodriver** and download files concurrently using **aria2c**.

---

## Features

* **Cloudflare Bypass Extraction**: Uses `nodriver` (real Chrome via CDP) serialized behind an `asyncio.Lock` on a single reused tab to resolve intermediate pages and capture direct download redirects.
* **Concurrent Single-Stream Downloads**: Runs concurrent workers (`--workers`, default `2`) from a shared queue, invoking `aria2c` per file (`--split=1`, `--max-connection-per-server=1`, `--continue=true`, `--timeout=30`, `--lowest-speed-limit=200K`) with a combined single-line progress bar (`W1 ... | W2 ...`) and URL-fragment filename preservation.
* **Dual-Connection Interface Binding**: Optional `--interfaces` binds workers round-robin to local IPs or interface names (adding `--disable-ipv6=true` for IPv4), retiring unavailable interfaces and requeuing interrupted downloads to surviving workers.
* **Automatic Retries**: Retries extraction + download up to `MAX_FILE_RETRIES` (default `3`) per file, preserving partial `.aria2` files so retries with fresh tokens resume cleanly.
* **Pause & Resume**: Tracks progress atomically in `progress.json` across sessions; type `p` + Enter at any time to stop after active downloads finish.
* **Session Logging**: Writes timestamped logs for download sessions to `logs/`.

---

## Project Structure

```text
Auto Downloader/
├── main.py                 # Entry point, CLI flags, worker pool, retry loop, pause listener
├── gui.py                  # Stdlib Tkinter desktop GUI
├── extractor.py            # Serialized nodriver browser lifecycle & URL extraction
├── downloader.py           # Direct aria2c subprocess runner & interface checks
├── progress_state.py       # progress.json persistence
├── logger.py               # Session logger setup and log() helper
├── self_check.py           # Stdlib mocked self-checks (no Chrome/aria2c required)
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
2. Run the downloader (CLI or desktop GUI):

```bash
python main.py
# Or launch the Tkinter desktop GUI:
python gui.py
```

* While running, type `p` (or `pause`) and press **Enter** to pause cleanly after active downloads finish, or press **Ctrl+C** to stop immediately (Chrome and all active `aria2c` processes are terminated cleanly, and partial `.aria2` files are kept for resume).

#### CLI Flags

* `--workers N`: Number of concurrent download workers (default: `2`, or `len(--interfaces)` when `--interfaces` is passed).
  ```bash
  python main.py --workers 3
  ```
* `--interfaces IP1,IP2`: Comma-separated local IP addresses or interface names to bind workers across (e.g., Wi-Fi + USB tethering).
  ```bash
  python main.py --interfaces 192.168.1.50,192.168.42.129
  ```
  Find your local IPv4 addresses first:
  * Windows: `ipconfig`
  * Linux: `ip -4 -br addr`
* `--status`: Show total, completed, failed, and remaining link counts without creating a log file.
  ```bash
  python main.py --status
  ```
* `--reset`: Delete `progress.json` to start fresh.
  ```bash
  python main.py --reset
  ```

#### Verification

Run the standalone mocked self-checks (uses only Python stdlib + mocks; no Chrome or `aria2c` needed):

```bash
python self_check.py
```

---

## Configuration

* `main.py`: `MAX_FILE_RETRIES` (default `3`), `--workers` (default `2` or `len(--interfaces)`), `--interfaces` (optional)
* `downloader.py`: `OUTPUT_DIR` (default `downloads/`), `USER_AGENT`, `REFERER`, and `aria2c` flags (`--timeout=30`, `--connect-timeout=15`, `--lowest-speed-limit=200K`, `--max-connection-per-server=1`, `--split=1`, `--continue=true`, `--console-log-level=error`, `--summary-interval=0`, `--download-result=hide`; plus `--interface=...` and `--disable-ipv6=true` for IPv4 when `--interfaces` is set).

---

## Logging

Each download run creates a timestamped log file in `logs/` (e.g., `logs_2026-12-04_14-30-00.txt`). Running with `--status` or `--reset` does not create a log file.
