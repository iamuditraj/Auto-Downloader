"""Stdlib-only mocked self-checks for Step 2 concurrent shared-queue workers."""

import asyncio
import contextlib
import io
import os
import tempfile
from unittest.mock import AsyncMock, patch

import downloader
import extractor
import logger
import main
import progress_state


class _FakeStdout:
    """Minimal async stream stub yielding predefined byte chunks."""

    def __init__(self, chunks: list[bytes]):
        self._chunks = iter(chunks)

    async def read(self, _size: int) -> bytes:
        return next(self._chunks, b"")


async def check_command_flags() -> None:
    """Verify aria2c invocation retains required single-connection and recovery flags."""
    captured_cmd: list[str] = []

    class _FakeProc:
        def __init__(self):
            self.returncode = 0
            self.stdout = _FakeStdout([b"[#abc123 5MiB/10MiB(50%) CN:1 DL:1.0MiB ETA:5s]\n", b""])

        async def wait(self) -> int:
            return 0

    async def fake_exec(*cmd, **_kwargs):
        captured_cmd.extend(cmd)
        return _FakeProc()

    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(downloader, "OUTPUT_DIR", tmpdir),
            patch.object(downloader.shutil, "which", return_value="aria2c"),
            patch.object(downloader.asyncio, "create_subprocess_exec", side_effect=fake_exec),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            res = await downloader.download_single_file(
                {
                    "original": "https://fuckingfast.co/abc123#archive.part01.rar",
                    "download_url": "https://dl.example.com/archive.part01.rar",
                }
            )

    assert res["succeeded"] is True, f"Expected download success, got: {res}"
    expected_flags = (
        "--split=1",
        "--max-connection-per-server=1",
        "--continue=true",
        "--lowest-speed-limit=200K",
        "--timeout=30",
    )
    for flag in expected_flags:
        assert flag in captured_cmd, f"Missing expected flag {flag!r} in {captured_cmd}"

    progress_events: list[tuple[str, str]] = []
    cb_buf = io.StringIO()
    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(downloader, "OUTPUT_DIR", tmpdir),
            patch.object(downloader.shutil, "which", return_value="aria2c"),
            patch.object(downloader.asyncio, "create_subprocess_exec", side_effect=fake_exec),
            contextlib.redirect_stdout(cb_buf),
        ):
            cb_res = await downloader.download_single_file(
                {
                    "original": "https://fuckingfast.co/abc123#archive.part01.rar",
                    "download_url": "https://dl.example.com/archive.part01.rar",
                },
                on_progress=lambda name, prog: progress_events.append((name, prog)),
            )

    assert cb_res["succeeded"] is True and cb_res["display_name"] == "archive.part01.rar"
    assert progress_events == [("archive.part01.rar", "[#abc123 5MiB/10MiB(50%) CN:1 DL:1.0MiB ETA:5s]")]
    assert cb_buf.getvalue() == "", f"Expected silent stdout with on_progress, got: {cb_buf.getvalue()!r}"


async def check_extractor_lock() -> None:
    """Verify concurrent extract_download_url() calls are serialized by the lazy lock."""
    in_flight = 0
    max_in_flight = 0

    async def fake_extract_from_tab(_browser, link: str) -> dict:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1
        return {"original": link, "download_url": f"https://dl.example.com/{link[-1]}", "status": "ok"}

    extractor._extract_lock = None
    extractor._extract_lock_loop = None

    with (
        patch.object(extractor, "_get_browser", AsyncMock(return_value=object())),
        patch.object(extractor, "_extract_from_tab", side_effect=fake_extract_from_tab),
    ):
        results = await asyncio.gather(
            *(extractor.extract_download_url(f"https://fuckingfast.co/id{i}") for i in range(3))
        )

    assert all(r["status"] == "ok" for r in results), f"Unexpected extract results: {results}"
    assert max_in_flight == 1, f"Expected max_in_flight == 1, got {max_in_flight}"


async def check_concurrent_queue() -> None:
    """Verify workers=2 drains 6 links concurrently with no duplicates."""
    links = [f"https://fuckingfast.co/id{i}#part{i:02d}.rar" for i in range(1, 7)]
    active_downloads = 0
    max_concurrent_downloads = 0
    downloaded: list[str] = []

    async def fake_extract(link: str) -> dict:
        await asyncio.sleep(0.005)
        return {"original": link, "download_url": f"https://dl.example.com/{link.split('#')[1]}", "status": "ok"}

    async def fake_download(entry: dict, file_label: str = "", on_progress=None) -> dict:
        nonlocal active_downloads, max_concurrent_downloads
        active_downloads += 1
        max_concurrent_downloads = max(max_concurrent_downloads, active_downloads)
        downloaded.append(entry["original"])
        name = entry["original"].split("#")[1]
        if on_progress is not None:
            on_progress(name, "[#a1b2c3 10MiB/20MiB(50%) CN:1 DL:2.0MiB ETA:5s]")
        await asyncio.sleep(0.04)
        active_downloads -= 1
        return {"succeeded": True, "url": entry["download_url"], "error": None, "display_name": name}

    buf = io.StringIO()
    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(progress_state, "PROGRESS_FILE", os.path.join(tmpdir, "progress.json")),
            contextlib.redirect_stdout(buf),
        ):
            main.pause_requested = False
            state = progress_state.load_progress()
            succeeded, failed, failed_urls = await main.run_workers(
                links,
                state,
                workers=2,
                extract_fn=fake_extract,
                download_fn=fake_download,
            )
            persisted = progress_state.load_progress()

    assert max_concurrent_downloads == 2, f"Expected 2 concurrent downloads, got {max_concurrent_downloads}"
    assert len(downloaded) == 6 and set(downloaded) == set(links), f"Duplicate or missing downloads: {downloaded}"
    assert (succeeded, failed, failed_urls) == (6, 0, []), f"Unexpected summary: {(succeeded, failed, failed_urls)}"
    assert set(persisted["completed"]) == set(links), f"Not all links persisted: {persisted}"
    assert progress_state.get_remaining(links, state) == [], "Expected no remaining links"


async def check_pause_behavior() -> None:
    """Verify setting pause_requested while 2 downloads are in-flight leaves the other 4 untouched."""
    links = [f"https://fuckingfast.co/id{i}#part{i:02d}.rar" for i in range(1, 7)]
    started: list[str] = []
    in_flight = 0
    both_in_flight = asyncio.Event()
    release_downloads = asyncio.Event()

    async def fake_extract(link: str) -> dict:
        await asyncio.sleep(0.005)
        return {"original": link, "download_url": f"https://dl.example.com/{link.split('#')[1]}", "status": "ok"}

    async def fake_download(entry: dict, file_label: str = "", on_progress=None) -> dict:
        nonlocal in_flight
        started.append(entry["original"])
        in_flight += 1
        if in_flight == 2:
            both_in_flight.set()
        await asyncio.wait_for(release_downloads.wait(), timeout=2.0)
        in_flight -= 1
        name = entry["original"].split("#")[1]
        return {"succeeded": True, "url": entry["download_url"], "error": None, "display_name": name}

    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(progress_state, "PROGRESS_FILE", os.path.join(tmpdir, "progress.json")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main.pause_requested = False
            state = progress_state.load_progress()
            try:
                task = asyncio.create_task(
                    main.run_workers(
                        links,
                        state,
                        workers=2,
                        extract_fn=fake_extract,
                        download_fn=fake_download,
                    )
                )
                await asyncio.wait_for(both_in_flight.wait(), timeout=2.0)
                main.pause_requested = True
                release_downloads.set()
                succeeded, failed, failed_urls = await task
            finally:
                main.pause_requested = False

    remaining = progress_state.get_remaining(links, state)
    assert len(started) == 2, f"Expected only 2 downloads started, got {len(started)}"
    assert (succeeded, failed, failed_urls) == (2, 0, []), f"Unexpected pause summary: {(succeeded, failed, failed_urls)}"
    assert set(state["completed"]) == set(started), "Expected only in-flight downloads marked completed"
    assert len(remaining) == 4 and set(remaining) == set(links) - set(started), f"Unexpected remaining: {remaining}"


async def check_interface_flags() -> None:
    """Verify --interface and --disable-ipv6 flags for IPv4, interface name, and None."""
    class _FakeProc:
        def __init__(self):
            self.returncode = 0
            self.stdout = _FakeStdout([b""])

        async def wait(self) -> int:
            return 0

    calls: list[list[str]] = []

    async def fake_exec(*cmd, **_kwargs):
        calls.append(list(cmd))
        return _FakeProc()

    entry = {
        "original": "https://fuckingfast.co/abc123#archive.part01.rar",
        "download_url": "https://dl.example.com/archive.part01.rar",
    }
    core_flags = (
        "--split=1",
        "--max-connection-per-server=1",
        "--continue=true",
        "--lowest-speed-limit=200K",
        "--timeout=30",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(downloader, "OUTPUT_DIR", tmpdir),
            patch.object(downloader.shutil, "which", return_value="aria2c"),
            patch.object(downloader.asyncio, "create_subprocess_exec", side_effect=fake_exec),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            for iface in ("192.168.1.50", "wlan0", None):
                res = await downloader.download_single_file(entry, interface=iface)
                assert res["succeeded"] is True

    ipv4_cmd, name_cmd, default_cmd = calls
    for flag in core_flags:
        assert flag in ipv4_cmd, f"Missing core flag {flag!r} in {ipv4_cmd}"
    assert "--interface=192.168.1.50" in ipv4_cmd and "--disable-ipv6=true" in ipv4_cmd
    assert "--interface=wlan0" in name_cmd and "--disable-ipv6=true" not in name_cmd
    assert not any(arg.startswith("--interface") or arg.startswith("--disable-ipv6") for arg in default_cmd)

    assert downloader.is_interface_available("wlan0") is True
    assert downloader.is_interface_available("127.0.0.1") is True
    with patch.object(downloader.socket, "socket", side_effect=OSError("cannot bind")):
        assert downloader.is_interface_available("192.0.2.1") is False


async def check_dual_interface_assignment() -> None:
    """Verify --interfaces sets default workers=len(interfaces) and binds both interfaces."""
    args = main.parse_args(["--interfaces", "10.0.0.1,10.0.0.2"])
    assert args.workers == 2, f"Expected workers == 2, got {args.workers}"
    assert args.interfaces == ["10.0.0.1", "10.0.0.2"], f"Unexpected interfaces: {args.interfaces}"

    links = [f"https://fuckingfast.co/id{i}#part{i:02d}.rar" for i in range(1, 5)]
    used: list[tuple[str, str | None]] = []

    async def fake_extract(link: str) -> dict:
        await asyncio.sleep(0.005)
        return {"original": link, "download_url": f"https://dl.example.com/{link.split('#')[1]}", "status": "ok"}

    async def fake_download(entry: dict, file_label: str = "", on_progress=None, interface: str | None = None) -> dict:
        used.append((entry["original"], interface))
        await asyncio.sleep(0.03)
        name = entry["original"].split("#")[1]
        return {"succeeded": True, "url": entry["download_url"], "error": None, "display_name": name}

    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(progress_state, "PROGRESS_FILE", os.path.join(tmpdir, "progress.json")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main.pause_requested = False
            state = progress_state.load_progress()
            succeeded, failed, failed_urls = await main.run_workers(
                links,
                state,
                workers=args.workers,
                extract_fn=fake_extract,
                download_fn=fake_download,
                interfaces=args.interfaces,
                interface_check_fn=lambda _: True,
            )

    downloaded_links = [link for link, _ in used]
    used_ifaces = {iface for _, iface in used}
    assert (succeeded, failed, failed_urls) == (4, 0, [])
    assert len(downloaded_links) == 4 and set(downloaded_links) == set(links)
    assert used_ifaces == {"10.0.0.1", "10.0.0.2"}, f"Expected both interfaces used, got {used_ifaces}"


async def check_dead_interface_failover() -> None:
    """Verify dead interface retires worker, requeues link, and survivor finishes all links."""
    links = [f"https://fuckingfast.co/id{i}#part{i:02d}.rar" for i in range(1, 5)]
    iface_up = {"10.0.0.1": True, "10.0.0.2": True}
    completed_by: dict[str, list[str]] = {"10.0.0.1": [], "10.0.0.2": []}
    failures_on_dead_iface = 0

    async def fake_extract(link: str) -> dict:
        await asyncio.sleep(0.005)
        return {"original": link, "download_url": f"https://dl.example.com/{link.split('#')[1]}", "status": "ok"}

    async def fake_download(entry: dict, file_label: str = "", on_progress=None, interface: str | None = None) -> dict:
        nonlocal failures_on_dead_iface
        name = entry["original"].split("#")[1]
        assert interface is not None
        if interface == "10.0.0.2":
            await asyncio.sleep(0.03)
            failures_on_dead_iface += 1
            iface_up["10.0.0.2"] = False
            return {"succeeded": False, "url": entry["download_url"], "error": "Network problem occurred", "display_name": name}
        await asyncio.sleep(0.005)
        completed_by[interface].append(entry["original"])
        return {"succeeded": True, "url": entry["download_url"], "error": None, "display_name": name}

    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(progress_state, "PROGRESS_FILE", os.path.join(tmpdir, "progress.json")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            main.pause_requested = False
            state = progress_state.load_progress()
            succeeded, failed, failed_urls = await main.run_workers(
                links,
                state,
                workers=2,
                extract_fn=fake_extract,
                download_fn=fake_download,
                interfaces=["10.0.0.1", "10.0.0.2"],
                interface_check_fn=lambda iface: iface_up[iface],
            )

    assert failures_on_dead_iface == 1, f"Expected W2 to fail once and retire, got {failures_on_dead_iface}"
    assert (succeeded, failed, failed_urls) == (4, 0, []), f"Unexpected summary: {(succeeded, failed, failed_urls)}"
    assert state["failed"] == [], f"Expected no failed links, got {state['failed']}"
    assert set(state["completed"]) == set(links)
    assert progress_state.get_remaining(links, state) == []
    assert len(completed_by["10.0.0.1"]) == 4 and completed_by["10.0.0.2"] == []


async def check_logger_callback() -> None:
    """Verify logger callback captures lines, suppresses stdout, and restores on None."""
    received: list[str] = []
    file_lines: list[str] = []
    suppressed_buf = io.StringIO()
    restored_buf = io.StringIO()

    with patch.object(logger._logger, "info", side_effect=file_lines.append):
        try:
            logger.set_log_callback(received.append)
            with contextlib.redirect_stdout(suppressed_buf):
                logger.log("\nfirst line\n\nsecond line\n")
                logger.log("\n\n")
            assert suppressed_buf.getvalue() == "", f"Expected suppressed stdout, got: {suppressed_buf.getvalue()!r}"
            assert received == ["first line", "second line"], f"Unexpected callback lines: {received}"
            assert file_lines == ["first line", "second line"], f"Unexpected file log lines: {file_lines}"
        finally:
            logger.set_log_callback(None)

        with contextlib.redirect_stdout(restored_buf):
            logger.log("restored stdout")
        assert restored_buf.getvalue() == "restored stdout\n", f"Expected restored stdout, got: {restored_buf.getvalue()!r}"
        assert received == ["first line", "second line"], f"Callback called after unregister: {received}"
        assert file_lines == ["first line", "second line", "restored stdout"], f"Missing file log line: {file_lines}"


async def check_worker_update_hook() -> None:
    """Verify run_workers(..., on_worker_update=cb) emits progress, clears with None, and avoids \\r."""
    links = [f"https://fuckingfast.co/id{i}#archive.part{i:02d}.rar" for i in range(1, 5)]
    events: list[tuple[int, str | None]] = []
    latest: dict[int, str | None] = {}

    def on_update(worker_id: int, status_text: str | None) -> None:
        events.append((worker_id, status_text))
        latest[worker_id] = status_text

    async def fake_extract(link: str) -> dict:
        await asyncio.sleep(0.005)
        return {"original": link, "download_url": f"https://dl.example.com/{link.split('#')[1]}", "status": "ok"}

    async def fake_download(entry: dict, file_label: str = "", on_progress=None) -> dict:
        name = entry["original"].split("#")[1]
        if on_progress is not None:
            on_progress(name, "[#a1b2c3 5MiB/10MiB(50%) CN:1 DL:2.0MiB ETA:5s]")
        await asyncio.sleep(0.03)
        return {"succeeded": True, "url": entry["download_url"], "error": None, "display_name": name}

    buf = io.StringIO()
    with tempfile.TemporaryDirectory() as tmpdir:
        with (
            patch.object(progress_state, "PROGRESS_FILE", os.path.join(tmpdir, "progress.json")),
            contextlib.redirect_stdout(buf),
        ):
            main.pause_requested = False
            state = progress_state.load_progress()
            succeeded, failed, failed_urls = await main.run_workers(
                links,
                state,
                workers=2,
                extract_fn=fake_extract,
                download_fn=fake_download,
                on_worker_update=on_update,
            )

    assert (succeeded, failed, failed_urls) == (4, 0, [])
    progress_events = [(wid, text) for wid, text in events if text is not None]
    assert len(progress_events) == 4, f"Expected 4 progress updates, got {progress_events}"
    assert {wid for wid, _ in progress_events} == {1, 2}, f"Expected updates from both workers: {progress_events}"
    for wid, text in progress_events:
        assert text and "archive.part" in text and "50%" in text and "DL:2.0MiB" in text and "ETA:5s" in text, (
            f"Unexpected status_text for W{wid}: {text!r}"
        )
        assert "#a1b2c3" not in text and "CN:1" not in text, f"Expected compacted progress: {text!r}"
    assert latest == {1: None, 2: None}, f"Expected all worker slots cleared with None, got {latest}"
    assert sum(1 for _, text in events if text is None) >= 4, f"Expected None clear per download: {events}"
    assert "\r" not in buf.getvalue(), f"Expected zero carriage returns in stdout, got: {buf.getvalue()!r}"


def main_checks() -> None:
    checks = [
        ("Command flags guard", check_command_flags),
        ("Extractor lock serialization", check_extractor_lock),
        ("Concurrent queue draining", check_concurrent_queue),
        ("Pause behavior", check_pause_behavior),
        ("Interface flags guard", check_interface_flags),
        ("Dual-interface assignment", check_dual_interface_assignment),
        ("Dead-interface failover", check_dead_interface_failover),
        ("Logger callback hook", check_logger_callback),
        ("Worker update hook", check_worker_update_hook),
    ]
    for name, fn in checks:
        asyncio.run(fn())
        print(f"[PASS] {name}")
    print("All self-checks passed.")


if __name__ == "__main__":
    main_checks()
