"""Downloader module - runs aria2c directly per file with clean terminal progress."""

import asyncio
import os
import re
import shutil
import sys
from urllib.parse import unquote, urlparse

from logger import log

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
)
REFERER = "https://fuckingfast.co"

ARIA2C_ERRORS = {
    2: "Download timed out",
    3: "Resource not found (HTTP 404)",
    5: "Download too slow (aborted by speed limit)",
    6: "Network problem occurred",
    8: "Server returned bad response (token likely expired)",
    9: "Not enough disk space",
    22: "HTTP error response (e.g. 403/500, token may be expired)",
    29: "Server overloaded or unavailable (HTTP 503)",
}

_PROGRESS_RE = re.compile(r"\[#[0-9a-f]+\s+[^\]]+\]")


def _safe_out_name(original_url: str) -> str | None:
    """Extract and sanitize a URL fragment into a safe basename, or None."""
    frag = unquote(urlparse(original_url).fragment)
    name = os.path.basename(frag.replace("\\", "/"))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    if not name or name in (".", ".."):
        return None
    return name


def _format_prefix(file_label: str, name: str, cols: int) -> str:
    """Build a compact '[i/N] filename' prefix that leaves room for aria2c stats."""
    max_name = min(36, max(12, cols - len(file_label) - 60))
    if len(name) > max_name:
        name = "..." + name[-(max_name - 3):]
    return f"{file_label} {name}".strip()


def _write_progress(progress_text: str, file_label: str, display_name: str) -> None:
    """Write a single-line progress update padded to fit the terminal width."""
    cols = shutil.get_terminal_size((100, 20)).columns
    prefix = _format_prefix(file_label, display_name, cols)
    rendered = f"{prefix} {progress_text}"
    sys.stdout.write(f"\r{rendered[:cols - 1].ljust(cols - 1)}")
    sys.stdout.flush()


async def _stream_progress(stream: asyncio.StreamReader, file_label: str, display_name: str) -> None:
    """Read aria2c output, prefixing its live progress line with file number and name."""
    buf = ""
    wrote_progress = False

    try:
        while chunk := await stream.read(1024):
            buf += chunk.decode("utf-8", errors="replace")

            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                text = line.split("\r")[-1].strip()
                if not text:
                    continue
                if match := _PROGRESS_RE.search(text):
                    _write_progress(match.group(0), file_label, display_name)
                    wrote_progress = True
                else:
                    if wrote_progress:
                        sys.stdout.write("\n")
                        wrote_progress = False
                    print(text)

            matches = list(_PROGRESS_RE.finditer(buf))
            if matches:
                _write_progress(matches[-1].group(0), file_label, display_name)
                wrote_progress = True
                buf = buf[matches[-1].end():]

        tail = buf.split("\r")[-1].strip()
        if tail:
            if wrote_progress:
                sys.stdout.write("\n")
                wrote_progress = False
            print(tail)
    finally:
        if wrote_progress:
            sys.stdout.write("\n")
            sys.stdout.flush()


async def download_single_file(entry: dict, file_label: str = "") -> dict:
    """
    Download a single file via aria2c CLI with a single-line prefixed progress readout.
    Leaves partial files intact on timeout/stall so retries can resume.

    Returns:
        dict: { "succeeded": bool, "url": str, "error": str | None }
    """
    url = entry.get("download_url")
    if not url:
        return {"succeeded": False, "url": "", "error": "No download URL"}

    if not shutil.which("aria2c"):
        raise RuntimeError(
            "aria2c not found. Install from https://aria2.github.io/ and add to PATH."
        )

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_name = _safe_out_name(entry.get("original") or "")
    display_name = out_name or os.path.basename(urlparse(url).path) or "file"

    # Single connection per file: dl.fuckingfast.co ignores Range end bytes, which causes
    # split connections to abort with errorCode=8 (Invalid range header).
    cmd = [
        "aria2c",
        "--max-connection-per-server=1",
        "--split=1",
        "--file-allocation=none",
        "--max-tries=1",
        "--timeout=45",
        "--connect-timeout=15",
        "--lowest-speed-limit=1K",
        "--continue=true",
        "--auto-file-renaming=false",
        "--content-disposition-default-utf8=true",
        "--console-log-level=error",
        "--summary-interval=0",
        "--download-result=hide",
        f"--dir={OUTPUT_DIR}",
        f"--user-agent={USER_AGENT}",
        f"--referer={REFERER}",
    ]
    if out_name:
        cmd.append(f"--out={out_name}")
    cmd.append(url)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        await _stream_progress(proc.stdout, file_label, display_name)
        await proc.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError, KeyboardInterrupt):
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
        raise

    if proc.returncode == 0:
        log(f"  [DONE] {out_name or url}")
        error = None
    else:
        error = ARIA2C_ERRORS.get(proc.returncode, f"exit code {proc.returncode}")

    return {"succeeded": proc.returncode == 0, "url": url, "error": error}
