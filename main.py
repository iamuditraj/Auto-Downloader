"""
Auto Downloader - Entry Point
Automates browser-based link extraction and file downloading.
Supports pause/resume via progress tracking and 'p' + Enter input.
"""

import argparse
import asyncio
import os
import re
import shutil
import sys
import threading
import time
from datetime import datetime

import nodriver as uc

from extractor import extract_download_url, shutdown_browser
from downloader import download_single_file, is_interface_available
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


_GID_RE = re.compile(r"^#[0-9a-f]+$")
_CN_RE = re.compile(r"^CN:\d+$")


def parse_args(argv=None) -> argparse.Namespace:
    """Parse CLI options."""
    parser = argparse.ArgumentParser(description="Auto Downloader")
    parser.add_argument("--status", action="store_true", help="Show progress summary and exit")
    parser.add_argument("--reset", action="store_true", help="Reset saved progress and exit")
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="Number of concurrent download workers (default: len(--interfaces) or 2)",
    )
    parser.add_argument(
        "--interfaces",
        type=str,
        default=None,
        help="Comma-separated local IPs or interface names for aria2c binding",
    )
    args = parser.parse_args(argv)

    if args.interfaces is not None:
        parsed = [item.strip() for item in args.interfaces.split(",") if item.strip()]
        if not parsed:
            parser.error("--interfaces requires at least one valid IP or interface name")
        args.interfaces = parsed

    if args.workers is None:
        args.workers = len(args.interfaces) if args.interfaces else 2
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    return args


def _compact_progress(progress_text: str) -> str:
    """Strip brackets, hex GID, and CN:N tokens from an aria2c progress snippet."""
    tokens = progress_text.strip("[]").split()
    return " ".join(t for t in tokens if not (_GID_RE.match(t) or _CN_RE.match(t)))


def _short_name(display_name: str, max_len: int = 16) -> str:
    """Shorten long filenames so multiple worker statuses fit on one line."""
    if len(display_name) > max_len:
        return "..." + display_name[-(max_len - 3):]
    return display_name


def _pause_listener():
    """Background thread: waits for 'p' + Enter to set pause flag."""
    global pause_requested
    while not pause_requested:
        try:
            user_input = input()
            if user_input.strip().lower() in ("p", "pause"):
                pause_requested = True
                log("\n[PAUSE] Pause requested — will stop after active downloads finish...")
        except EOFError:
            break


async def run_workers(
    remaining: list[str],
    state: dict,
    workers: int = 2,
    extract_fn=extract_download_url,
    download_fn=download_single_file,
    interfaces: list[str] | None = None,
    interface_check_fn=is_interface_available,
    on_worker_update=None,
) -> tuple[int, int, list[str]]:
    """Process remaining links concurrently using a shared asyncio.Queue."""
    if workers < 1:
        raise ValueError("workers must be at least 1")
    if not remaining:
        return 0, 0, []

    total = len(remaining)
    queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
    for idx, link in enumerate(remaining, start=1):
        queue.put_nowait((idx, link))

    succeeded = 0
    failed = 0
    failed_urls: list[str] = []
    active_status: dict[int, str] = {}
    status_visible = False
    in_flight_workers = 0
    work_event = asyncio.Event()

    def _clear_status() -> None:
        nonlocal status_visible
        if on_worker_update is not None:
            status_visible = False
            return
        if status_visible:
            width = max(1, shutil.get_terminal_size((100, 20)).columns - 1)
            sys.stdout.write("\r" + " " * width + "\r")
            sys.stdout.flush()
            status_visible = False

    def _render_status() -> None:
        nonlocal status_visible
        if on_worker_update is not None:
            return
        if not active_status:
            _clear_status()
            return
        width = max(1, shutil.get_terminal_size((100, 20)).columns - 1)
        line = " | ".join(active_status[wid] for wid in sorted(active_status))
        sys.stdout.write(f"\r{line[:width].ljust(width)}")
        sys.stdout.flush()
        status_visible = True

    def _log_clean(msg: str) -> None:
        _clear_status()
        log(msg)

    async def _worker(worker_id: int) -> None:
        nonlocal succeeded, failed, in_flight_workers
        worker_iface = interfaces[(worker_id - 1) % len(interfaces)] if interfaces else None

        def _make_progress_cb(label: str):
            def _on_progress(display_name: str, progress_text: str) -> None:
                compact = _compact_progress(progress_text)
                if on_worker_update is not None:
                    status_text = " ".join(p for p in (label, display_name, compact) if p)
                    on_worker_update(worker_id, status_text)
                    return
                active_status[worker_id] = (
                    f"W{worker_id} {label} {_short_name(display_name)} {compact}".strip()
                )
                _render_status()
            return _on_progress

        def _retire_if_down(idx: int, link: str, file_label: str) -> bool:
            if worker_iface is not None and not interface_check_fn(worker_iface):
                queue.put_nowait((idx, link))
                _log_clean(
                    f"  [IFACE] W{worker_id} ({worker_iface}) went down — "
                    f"requeued {file_label} and retiring worker."
                )
                return True
            return False

        try:
            while not pause_requested:
                if worker_iface is not None and not interface_check_fn(worker_iface):
                    _log_clean(
                        f"  [IFACE] W{worker_id} ({worker_iface}) unavailable — retiring worker."
                    )
                    break

                try:
                    idx, link = queue.get_nowait()
                except asyncio.QueueEmpty:
                    # Wait briefly if sibling workers are still active and could requeue on failover.
                    if not interfaces or in_flight_workers == 0:
                        break
                    work_event.clear()
                    if queue.empty() and in_flight_workers > 0 and not pause_requested:
                        try:
                            await asyncio.wait_for(work_event.wait(), timeout=0.5)
                        except asyncio.TimeoutError:
                            pass
                    continue

                in_flight_workers += 1
                retired_iface = False
                try:
                    file_label = f"[{idx}/{total}]"
                    success = False
                    paused_mid_item = False

                    for attempt in range(1, MAX_FILE_RETRIES + 1):
                        if pause_requested:
                            paused_mid_item = True
                            break
                        if _retire_if_down(idx, link, file_label):
                            retired_iface = True
                            break
                        if attempt > 1:
                            _log_clean(
                                f"\n  [RETRY] {file_label} Attempt {attempt}/{MAX_FILE_RETRIES} "
                                "— re-extracting token..."
                            )

                        _log_clean(f"  {file_label} Extracting download token: {link}")
                        result = await extract_fn(link)

                        if result["status"] != "ok":
                            _log_clean(
                                f"  [EXTRACT FAIL] {file_label} Could not extract token "
                                f"(attempt {attempt}/{MAX_FILE_RETRIES})"
                            )
                            if pause_requested:
                                paused_mid_item = True
                                break
                            if _retire_if_down(idx, link, file_label):
                                retired_iface = True
                                break
                            continue

                        if pause_requested:
                            paused_mid_item = True
                            break
                        if _retire_if_down(idx, link, file_label):
                            retired_iface = True
                            break

                        _log_clean(f"  ✓ {file_label} Token extracted. Starting download...")

                        dl_kwargs = {
                            "file_label": file_label,
                            "on_progress": _make_progress_cb(file_label),
                        }
                        if worker_iface is not None:
                            dl_kwargs["interface"] = worker_iface

                        try:
                            dl_result = await download_fn(result, **dl_kwargs)
                        finally:
                            active_status.pop(worker_id, None)
                            _render_status()
                            if on_worker_update is not None:
                                on_worker_update(worker_id, None)

                        if dl_result["succeeded"]:
                            success = True
                            _log_clean(f"  [DONE] {file_label} {dl_result.get('display_name') or link}")
                            break

                        _log_clean(
                            f"  [DOWNLOAD FAIL] {file_label} {dl_result.get('error', 'unknown')} "
                            f"— attempt {attempt}/{MAX_FILE_RETRIES}"
                        )
                        if pause_requested:
                            paused_mid_item = True
                            break
                        if _retire_if_down(idx, link, file_label):
                            retired_iface = True
                            break

                    if success:
                        succeeded += 1
                        mark_completed(state, link)
                    elif retired_iface:
                        break
                    elif paused_mid_item:
                        _log_clean(
                            f"  [PAUSE] {file_label} Stopped before completion — will resume next run."
                        )
                    else:
                        failed += 1
                        failed_urls.append(link)
                        mark_failed(state, link)
                        _log_clean(f"  [SKIP] {file_label} Failed after {MAX_FILE_RETRIES} attempts")
                finally:
                    in_flight_workers -= 1
                    work_event.set()
        finally:
            active_status.pop(worker_id, None)
            _render_status()
            if on_worker_update is not None:
                on_worker_update(worker_id, None)

    worker_tasks = [
        asyncio.create_task(_worker(worker_id))
        for worker_id in range(1, min(workers, total) + 1)
    ]
    try:
        await asyncio.gather(*worker_tasks)
    except (asyncio.CancelledError, KeyboardInterrupt):
        for task in worker_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*worker_tasks, return_exceptions=True)
        raise
    finally:
        _clear_status()

    if pause_requested:
        log(f"\n[PAUSE] Stopped. {queue.qsize()} queued file(s) remaining.")
    elif queue.qsize() > 0:
        log(
            f"\n[WARN] Stopped early — {queue.qsize()} queued file(s) remaining "
            "(all bound interfaces unavailable)."
        )

    return succeeded, failed, failed_urls


async def async_main(args: argparse.Namespace | None = None):
    global pause_requested
    pause_requested = False

    if args is None:
        args = parse_args()

    # Handle --reset and --status before setup_logger() so no empty log file is created
    if args.reset:
        reset_progress()
        return

    links = load_links()
    state = load_progress()

    if args.status:
        remaining = get_remaining(links, state)
        log(f"  Total links   : {len(links)}")
        log(f"  Completed     : {len(state['completed'])}")
        log(f"  Failed        : {len(state['failed'])}")
        log(f"  Remaining     : {len(remaining)}")
        return

    if args.interfaces:
        unavailable = [iface for iface in args.interfaces if not is_interface_available(iface)]
        if unavailable:
            raise RuntimeError(f"Unavailable interface IP(s): {', '.join(unavailable)}")

    log_file = setup_logger()
    start_time = time.time()

    log(f"\n{'=' * 60}")
    log(f"  AUTO DOWNLOADER — {datetime.today().strftime('%Y-%m-%d %H:%M:%S')}")
    log(f"{'=' * 60}")

    # Capture previously failed count before clearing for this session's retry
    prev_failed = len(state["failed"])
    clear_failed(state)

    remaining = get_remaining(links, state)
    active_workers = min(args.workers, len(remaining)) if remaining else args.workers

    log(f"  Total links   : {len(links)}")
    log(f"  Completed     : {len(state['completed'])}")
    log(f"  Failed        : {prev_failed}")
    log(f"  Remaining     : {len(remaining)}")
    log(f"  Workers       : {active_workers}")
    if args.interfaces:
        mapping = ", ".join(
            f"W{wid}={args.interfaces[(wid - 1) % len(args.interfaces)]}"
            for wid in range(1, active_workers + 1)
        )
        log(f"  Interfaces    : {mapping}")
    log(f"{'=' * 60}")

    if not remaining:
        log("\nAll files already downloaded! Use --reset to start fresh.")
        return

    log("\n  Type 'p' + Enter at any time to pause (active downloads will finish before stopping).\n")

    listener = threading.Thread(target=_pause_listener, daemon=True)
    listener.start()

    try:
        succeeded, failed, failed_urls = await run_workers(
            remaining,
            state,
            workers=args.workers,
            interfaces=args.interfaces,
        )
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
    cli_args = parse_args()
    loop = uc.loop()
    try:
        loop.run_until_complete(async_main(cli_args))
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
