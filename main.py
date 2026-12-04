"""
Auto Downloader - Entry Point
Automates browser-based link extraction and file downloading.
Supports pause/resume via progress tracking and 'p' + Enter input.
"""

import asyncio
import os
import sys
import threading
import time
from datetime import datetime

import nodriver as uc

from extractor import extract_download_url, shutdown_browser
from downloader import download_single_file
from progress_state import (
    load_progress,
    mark_completed,
    mark_failed,
    get_remaining,
    reset_progress,
    clear_failed,
)
from logger import setup_logger, log

MAX_FILE_RETRIES = 3
LINKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "links", "links.txt")

# --- Pause flag (set by background listener thread) ---
pause_requested = False


def load_links() -> list[str]:
    """Read URLs from links/links.txt lazily, stripping comments/blanks and deduplicating."""
    if not os.path.exists(LINKS_FILE):
        log(f"[WARN] {LINKS_FILE} not found. Please create it and paste your links.")
        return []
    with open(LINKS_FILE, "r", encoding="utf-8") as f:
        lines = (line.strip() for line in f)
        return list(dict.fromkeys(line for line in lines if line and not line.startswith("#")))


def _pause_listener():
    """Background thread: waits for 'p' + Enter to set pause flag."""
    global pause_requested
    while not pause_requested:
        try:
            user_input = input()
            if user_input.strip().lower() in ("p", "pause"):
                pause_requested = True
                log("\n[PAUSE] Pause requested — will stop after current file completes...")
        except EOFError:
            break


async def async_main():
    # Handle --reset and --status before setup_logger() so no empty log file is created
    if "--reset" in sys.argv:
        reset_progress()
        return

    links = load_links()
    state = load_progress()

    if "--status" in sys.argv:
        remaining = get_remaining(links, state)
        log(f"  Total links   : {len(links)}")
        log(f"  Completed     : {len(state['completed'])}")
        log(f"  Failed        : {len(state['failed'])}")
        log(f"  Remaining     : {len(remaining)}")
        return

    log_file = setup_logger()
    start_time = time.time()

    log(f"\n{'=' * 60}")
    log(f"  AUTO DOWNLOADER — {datetime.today().strftime('%Y-%m-%d %H:%M:%S')}")
    log(f"{'=' * 60}")

    # Capture previously failed count before clearing for this session's retry
    prev_failed = len(state["failed"])
    clear_failed(state)

    remaining = get_remaining(links, state)

    log(f"  Total links   : {len(links)}")
    log(f"  Completed     : {len(state['completed'])}")
    log(f"  Failed        : {prev_failed}")
    log(f"  Remaining     : {len(remaining)}")
    log(f"{'=' * 60}")

    if not remaining:
        log("\nAll files already downloaded! Use --reset to start fresh.")
        return

    log("\n  Type 'p' + Enter at any time to pause after the current file.\n")

    listener = threading.Thread(target=_pause_listener, daemon=True)
    listener.start()

    succeeded = 0
    failed = 0
    failed_urls = []

    try:
        for i, link in enumerate(remaining):
            if pause_requested:
                log(f"\n[PAUSE] Stopped. {len(remaining) - i} file(s) remaining.")
                break

            log(f"\n{'—' * 60}")
            log(f"  [{i + 1}/{len(remaining)}] {link}")
            log(f"{'—' * 60}")

            success = False

            for attempt in range(1, MAX_FILE_RETRIES + 1):
                if attempt > 1:
                    log(f"\n  [RETRY] Attempt {attempt}/{MAX_FILE_RETRIES} — re-extracting token...")

                log("  Extracting download token...")
                result = await extract_download_url(link)

                if result["status"] != "ok":
                    log(f"  [EXTRACT FAIL] Could not extract token (attempt {attempt}/{MAX_FILE_RETRIES})")
                    continue

                log("  ✓ Token extracted. Starting download...")

                dl_result = await download_single_file(result, file_label=f"[{i + 1}/{len(remaining)}]")

                if dl_result["succeeded"]:
                    success = True
                    break
                log(f"  [DOWNLOAD FAIL] {dl_result.get('error', 'unknown')} — attempt {attempt}/{MAX_FILE_RETRIES}")

            if success:
                succeeded += 1
                mark_completed(state, link)
            else:
                failed += 1
                failed_urls.append(link)
                mark_failed(state, link)
                log(f"  [SKIP] Failed after {MAX_FILE_RETRIES} attempts")
    finally:
        shutdown_browser()

    elapsed = time.time() - start_time

    log(f"\n{'=' * 60}")
    log("  SESSION SUMMARY")
    log(f"  Files processed       : {succeeded + failed}")
    log(f"  Succeeded             : {succeeded}")
    log(f"  Failed                : {failed}")

    if failed_urls:
        log("  Failed URLs:")
        for url in failed_urls:
            log(f"    • {url}")

    remaining_after = get_remaining(links, state)
    if pause_requested and remaining_after:
        log(f"  Remaining (paused)    : {len(remaining_after)}")

    log(f"  Time elapsed          : {elapsed:.1f}s")
    log(f"{'=' * 60}")

    if remaining_after:
        log("\nRun main.py again to continue from where you left off.")
    else:
        log("\nAll done! All files downloaded.")

    log(f"Session log saved to: {log_file}")


if __name__ == "__main__":
    loop = uc.loop()
    try:
        loop.run_until_complete(async_main())
    except KeyboardInterrupt:
        log("\n[FORCE STOP] Ctrl+C — session terminated immediately.")
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            try:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
        sys.exit(1)
    except RuntimeError as e:
        log(f"\n[ERROR] {e}")
        sys.exit(1)
    finally:
        shutdown_browser()
