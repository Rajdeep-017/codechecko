"""Logging configuration for the application."""

import logging
from typing import Final

LOG_FORMAT: Final = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT: Final = "%Y-%m-%d %H:%M:%S"

_configured = False


def configure_logging(debug: bool = False) -> None:
    """Configure root logging once with timestamps and log levels."""
    global _configured

    level = logging.DEBUG if debug else logging.INFO
    root_logger = logging.getLogger()

    if not _configured:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT))
        root_logger.addHandler(handler)
        _configured = True

    root_logger.setLevel(level)
