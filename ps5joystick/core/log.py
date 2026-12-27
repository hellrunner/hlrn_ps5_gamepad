"""Logging setup: logs/bridge.log (rotating, utf-8) + console.

Library modules do ``log = get_logger("name")``; the entry point calls ``setup_logging()`` once.
"""
import logging
import logging.handlers
import os
import sys
from pathlib import Path

ROOT_NAME = "ps5joystick"
# As a single exe there is no project folder: the log goes next to the settings.
LOG_DIR = (Path(os.environ.get("APPDATA") or Path.home()) / "DS5Bridge" / "logs" if getattr(sys, "frozen", False)
           else Path(__file__).resolve().parents[2] / "logs")
LOG_FILE = LOG_DIR / "bridge.log"


def get_logger(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{ROOT_NAME}.{name}" if name else ROOT_NAME)


def setup_logging(verbose: bool = False) -> logging.Logger:
    """Configure the package logger. Safe to call repeatedly (handlers are replaced)."""
    logger = logging.getLogger(ROOT_NAME)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False

    try:  # Russian text on legacy console code pages must not crash logging
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    logger.addHandler(console)

    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(fh)
    except OSError as e:
        logger.warning("Не удалось открыть лог-файл %s: %s", LOG_FILE, e)
    return logger
