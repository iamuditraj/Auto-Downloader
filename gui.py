"""Stdlib-only Tkinter desktop GUI for Auto Downloader."""

import asyncio
import os
import queue
import threading
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk

import downloader
import extractor
import logger
import main
import progress_state


def _btn(parent: tk.Widget, text: str, cmd, side: str = "left", **kw) -> ttk.Button:
    btn = ttk.Button(parent, text=text, command=cmd, **kw)
    btn.pack(side=side, padx=(0, 6) if side == "left" else 0)
    return btn


class DownloaderApp:
    """Desktop GUI controller wrapping main.run_workers and logger callbacks."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Auto Downloader")
        self.root.geometry("780x680")
        self.root.minsize(640, 520)

        self._queue: queue.Queue = queue.Queue()
        self._loop_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._stop_requested = False
        self._active_links: list[str] | None = None
        self._active_state: dict | None = None
        self._worker_thread_ref: threading.Thread | None = None
        self._running = False
        self._after_id: str | None = None
        self._worker_vars: dict[int, tk.StringVar] = {}
        self.workers_var, self.interfaces_var, self.summary_var = (
            tk.StringVar(value="2"), tk.StringVar(), tk.StringVar(),
        )

        self._build_ui()
        logger.set_log_callback(self._on_log_line)
        self.load_links()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_queue()

    def _build_ui(self) -> None:
        root_pad = ttk.Frame(self.root, padding=10)
        root_pad.pack(fill="both", expand=True)

        links_box = ttk.LabelFrame(root_pad, text="Links (links/links.txt)", padding=6)
        links_box.pack(fill="both", expand=True, pady=(0, 8))
        links_bar = ttk.Frame(links_box)
        links_bar.pack(fill="x", pady=(0, 4))
        self.load_btn = _btn(links_bar, "Load", self.load_links)
        self.save_btn = _btn(links_bar, "Save", self.save_links)
        self.links_text = scrolledtext.ScrolledText(links_box, height=7, wrap="none")
        self.links_text.pack(fill="both", expand=True)

        settings = ttk.Frame(root_pad)
        settings.pack(fill="x", pady=(0, 8))
        ttk.Label(settings, text="Workers:").pack(side="left")
        self.workers_spin = ttk.Spinbox(settings, from_=1, to=32, width=5, textvariable=self.workers_var)
        self.workers_spin.pack(side="left", padx=(4, 14))
        ttk.Label(settings, text="Interfaces:").pack(side="left")
        self.interfaces_entry = ttk.Entry(settings, textvariable=self.interfaces_var, width=28)
        self.interfaces_entry.pack(side="left", padx=(4, 6))
        ttk.Label(settings, text="(optional, e.g. 192.168.1.50,192.168.42.129)").pack(side="left")

        controls = ttk.Frame(root_pad)
        controls.pack(fill="x", pady=(0, 6))
        self.start_btn = _btn(controls, "Start", self._on_start)
        self.pause_btn = _btn(controls, "Pause", self._on_pause, state="disabled")
        self.stop_btn = _btn(controls, "Stop", self._on_stop, state="disabled")
        self.reset_btn = _btn(controls, "Reset Progress", self._on_reset, side="right")
        self._idle_widgets = (
            self.links_text, self.load_btn, self.save_btn,
            self.workers_spin, self.interfaces_entry, self.start_btn, self.reset_btn,
        )
        ttk.Label(root_pad, textvariable=self.summary_var, padding=(2, 4)).pack(fill="x", pady=(0, 6))

        workers_frame = ttk.LabelFrame(root_pad, text="Active Workers", padding=6)
        workers_frame.pack(fill="x", pady=(0, 8))
        self.workers_box = ttk.Frame(workers_frame)
        self.workers_box.pack(fill="x")
        self._init_worker_rows(0)

        log_frame = ttk.LabelFrame(root_pad, text="Session Log", padding=6)
        log_frame.pack(fill="both", expand=True)
        self.log_text = scrolledtext.ScrolledText(log_frame, height=11, wrap="word", state="disabled")
        self.log_text.pack(fill="both", expand=True)

    def _init_worker_rows(self, count: int) -> None:
        for child in self.workers_box.winfo_children():
            child.destroy()
        self._worker_vars.clear()
        if count <= 0:
            ttk.Label(self.workers_box, text="No active workers.").pack(anchor="w")
            return
        for wid in range(1, count + 1):
            self._add_worker_row(wid)

    def _add_worker_row(self, wid: int) -> tk.StringVar:
        row = ttk.Frame(self.workers_box)
        row.pack(fill="x", pady=1)
        ttk.Label(row, text=f"W{wid}:", width=4).pack(side="left")
        var = tk.StringVar(value="Idle")
        ttk.Label(row, textvariable=var, anchor="w").pack(side="left", fill="x", expand=True)
        self._worker_vars[wid] = var
        return var

    def _parse_links(self) -> list[str]:
        lines = (line.strip() for line in self.links_text.get("1.0", "end-1c").splitlines())
        return list(dict.fromkeys(line for line in lines if line and not line.startswith("#")))

    def load_links(self) -> None:
        self.links_text.delete("1.0", "end")
        if os.path.exists(main.LINKS_FILE):
            with open(main.LINKS_FILE, "r", encoding="utf-8") as f:
                self.links_text.insert("1.0", f.read())
        self._refresh_summary()

    def save_links(self) -> None:
        os.makedirs(os.path.dirname(main.LINKS_FILE), exist_ok=True)
        with open(main.LINKS_FILE, "w", encoding="utf-8") as f:
            f.write(self.links_text.get("1.0", "end-1c"))
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        snapshot = None
        if self._running:
            with self._loop_lock:
                if self._active_links is not None and self._active_state is not None:
                    snapshot = (
                        self._active_links,
                        {
                            "completed": list(self._active_state["completed"]),
                            "failed": list(self._active_state["failed"]),
                        },
                    )
        if snapshot is not None:
            links, state = snapshot
        else:
            links = self._parse_links()
            state = progress_state.load_progress()
        remaining = progress_state.get_remaining(links, state)
        self.summary_var.set(
            f"Total: {len(links)}   |   Completed: {len(state['completed'])}   |   "
            f"Failed: {len(state['failed'])}   |   Remaining: {len(remaining)}"
        )

    def _set_running(self, running: bool) -> None:
        self._running = running
        idle_state, run_state = ("disabled", "normal") if running else ("normal", "disabled")
        for widget in self._idle_widgets:
            widget.configure(state=idle_state)
        self.pause_btn.configure(state=run_state)
        self.stop_btn.configure(state=run_state)

    def _on_start(self) -> None:
        if self._running:
            return
        try:
            workers = int(self.workers_var.get().strip())
            if workers < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Invalid Workers", "Workers must be an integer >= 1.")
            return

        self.save_links()
        raw_ifaces = self.interfaces_var.get().strip()
        interfaces = [i.strip() for i in raw_ifaces.split(",") if i.strip()] if raw_ifaces else None
        if raw_ifaces and not interfaces:
            messagebox.showerror("Invalid Interfaces", "Enter comma-separated IPs/names or leave blank.")
            return
        if interfaces:
            unavailable = [i for i in interfaces if not downloader.is_interface_available(i)]
            if unavailable:
                messagebox.showerror("Unavailable Interface", f"Unavailable interface(s): {', '.join(unavailable)}")
                return

        links = self._parse_links()
        if not links:
            messagebox.showinfo("No Links", "Add at least one URL in the Links box first.")
            return

        state = progress_state.load_progress()
        pending = len([u for u in links if u not in set(state["completed"])])
        self._init_worker_rows(min(workers, pending) if pending else 0)
        with self._loop_lock:
            self._stop_requested = False
        self._set_running(True)
        self._worker_thread_ref = threading.Thread(
            target=self._run_worker_thread, args=(workers, interfaces), daemon=True,
        )
        self._worker_thread_ref.start()

    def _run_worker_thread(self, workers: int, interfaces: list[str] | None) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        summary_msg: str | None = None
        try:
            main.pause_requested = False
            log_file = logger.setup_logger()
            links = main.load_links()
            state = progress_state.load_progress()
            progress_state.clear_failed(state)
            with self._loop_lock:
                self._active_links, self._active_state = links, state
            remaining = progress_state.get_remaining(links, state)
            if not remaining:
                logger.log("All files already downloaded! Use Reset Progress to start fresh.")
                return

            iface_info = f", interfaces={','.join(interfaces)}" if interfaces else ""
            logger.log(f"Starting session: {len(remaining)} remaining, {min(workers, len(remaining))} worker(s){iface_info}")
            with self._loop_lock:
                if self._stop_requested:
                    summary_msg = "Session stopped by user."
                    return
                task = loop.create_task(main.run_workers(
                    remaining, state, workers=workers, interfaces=interfaces,
                    on_worker_update=lambda wid, text: self._queue.put(("worker", wid, text)),
                ))
                self._loop, self._task = loop, task
            succeeded, failed, _ = loop.run_until_complete(task)
            summary_msg = f"Session finished: {succeeded} succeeded, {failed} failed. Log: {log_file}"
        except asyncio.CancelledError:
            summary_msg = "Session stopped by user."
        except Exception as e:
            logger.log(f"[ERROR] {e}")
        finally:
            with self._loop_lock:
                self._loop = self._task = None
                self._active_links = self._active_state = None
            extractor.shutdown_browser()
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                try:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                except Exception:
                    pass
            loop.close()
            if summary_msg:
                logger.log(summary_msg)
            self._queue.put(("done", None))

    def _on_pause(self) -> None:
        if self._running:
            main.pause_requested = True
            self.pause_btn.configure(state="disabled")
            logger.log("[PAUSE] Pause requested — will stop after active downloads finish...")

    def _on_stop(self) -> None:
        if self._running:
            self.pause_btn.configure(state="disabled")
            self.stop_btn.configure(state="disabled")
            logger.log("[STOP] Cancelling active downloads...")
            self._cancel_run()

    def _on_reset(self) -> None:
        if not self._running and messagebox.askyesno("Reset Progress", "Delete saved progress and start fresh?"):
            progress_state.reset_progress()
            self._refresh_summary()

    def _cancel_run(self) -> None:
        with self._loop_lock:
            self._stop_requested = True
            loop, task = self._loop, self._task
        if loop is not None and task is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def _on_log_line(self, line: str) -> None:
        self._queue.put(("log", f"[{datetime.now().strftime('%H:%M:%S')}] {line}"))

    def _poll_queue(self) -> None:
        log_batch: list[str] = []
        finished = False
        while True:
            try:
                kind, *payload = self._queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                log_batch.append(payload[0])
            elif kind == "worker":
                wid, text = payload
                var = self._worker_vars.get(wid) or self._add_worker_row(wid)
                var.set(text if text else "Idle")
            elif kind == "done":
                finished = True

        if log_batch:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", "\n".join(log_batch) + "\n")
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        if finished:
            self._set_running(False)
            for var in self._worker_vars.values():
                var.set("Idle")
            self._refresh_summary()
        elif self._running:
            self._refresh_summary()
        self._after_id = self.root.after(100, self._poll_queue)

    def _on_close(self) -> None:
        if self._after_id is not None:
            self.root.after_cancel(self._after_id)
            self._after_id = None
        thread = self._worker_thread_ref
        if thread is not None and thread.is_alive():
            self._cancel_run()
            thread.join(timeout=6.0)
            if thread.is_alive():
                extractor.shutdown_browser()
        logger.set_log_callback(None)
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    DownloaderApp(root)
    root.mainloop()
