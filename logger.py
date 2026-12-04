"""Shared logging setup and console/file log helper."""

import logging
import os
from datetime import datetime

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
_logger = logging.getLogger("autodownloader")
_logger.propagate = False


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
    """Print to console and write non-empty lines to the session log file."""
    print(msg)
    clean_msg = msg.strip("\n")
    if clean_msg:
        for line in clean_msg.split("\n"):
            _logger.info(line)
