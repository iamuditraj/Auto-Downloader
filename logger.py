"""Shared logging setup and console/file log helper."""

import logging
import os
from datetime import datetime

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
_logger = logging.getLogger("autodownloader")
_logger.propagate = False
_log_callback = None


def set_log_callback(cb) -> None:
    """Register or clear a line callback for GUI log output."""
    global _log_callback
    _log_callback = cb


def setup_logger() -> str:
    """Configure the session file handler and return its log file path."""
    if _logger.handlers:
        return _logger.handlers[0].baseFilename

    os.makedirs(LOG_DIR, exist_ok=True)
    log_file = os.path.join(LOG_DIR, f"logs_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.txt")
    _logger.setLevel(logging.INFO)
    handler = logging.FileHandler(log_file, mode="a", encoding="utf-8")
    handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    _logger.addHandler(handler)
    return log_file


def log(msg: str) -> None:
    """Print to console (or forward lines to callback) and write to the session log file."""
    cb = _log_callback
    if cb is None:
        print(msg)
    clean_msg = msg.strip("\n")
    if clean_msg:
        for line in clean_msg.split("\n"):
            if not line:
                continue
            _logger.info(line)
            if cb is not None:
                cb(line)
