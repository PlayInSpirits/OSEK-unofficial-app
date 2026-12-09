"""Local diagnostic events. Never record credentials, message bodies or URL queries."""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ОСЭК-Remastered"
LOG_FILE = LOG_DIR / "events.txt"
logger = logging.getLogger("osek")


class DiagnosticFormatter(logging.Formatter):
    """Keep the failing code location without logging exception values or locals."""

    def formatException(self, exc_info):
        error_type, _, trace = exc_info
        frames = [error_type.__name__]
        while trace is not None:
            code = trace.tb_frame.f_code
            frames.append(f"  {Path(code.co_filename).name}:{trace.tb_lineno} in {code.co_name}")
            trace = trace.tb_next
        return "\n".join(frames)


def setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.setLevel(logging.INFO)
    # Parent handlers must not reformat exception values containing credentials.
    logger.propagate = False
    if not logger.handlers:
        handler = RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
        handler.setFormatter(DiagnosticFormatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    logger.info("app_start")

    def uncaught(exc_type, exc_value, traceback):
        logger.error("uncaught_python_error type=%s", exc_type.__name__)
        sys.__excepthook__(exc_type, exc_value, traceback)

    sys.excepthook = uncaught
