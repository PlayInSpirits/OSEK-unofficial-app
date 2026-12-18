"""Local diagnostics. Keep only technical metadata, never text, URLs, paths or credentials."""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ОСЭК-Remastered"
LOG_FILE = LOG_DIR / ("OSEK-Diagnostics.log" if os.name == "nt" else "events.txt")
MAX_BYTES = 2_000_000
logger = logging.getLogger("osek")
# The Windows launcher and the child share a random ID for this launch only.
_run = os.environ.get("OSEK_RUN_ID", "")
RUN_ID = _run if re.fullmatch("[0-9a-f]{12}", _run) else os.urandom(6).hex()


class DiagnosticFormatter(logging.Formatter):
    """Keep code locations and numeric error codes, never exception values or locals."""

    def formatException(self, exc_info):
        error_type, error, trace = exc_info
        lines = []
        seen = set()
        while error_type and id(error) not in seen and len(seen) < 5:
            seen.add(id(error))
            info = [error_type.__name__]
            for field in ("errno", "winerror", "hresult", "HResult", "returncode"):
                try:
                    value = getattr(error, field, None)
                except Exception:  # noqa: BLE001, S112 - native error properties may themselves throw during formatting
                    continue
                if type(value) is int:
                    info.append(f"{field}=0x{value & 0xffffffff:08X}" if field.lower() == "hresult"
                                else f"{field}={value}")
            lines.append(" ".join(info))
            while trace is not None:
                code = trace.tb_frame.f_code
                lines.append(f"  {Path(code.co_filename).name}:{trace.tb_lineno} in {code.co_name}")
                trace = trace.tb_next
            error = error.__cause__ or error.__context__ if error is not None else None
            if error is None:
                break
            error_type, trace = type(error), error.__traceback__
        return "\n".join(lines)


class WebViewEvents(logging.Handler):
    """pywebview can include entire scripts and native exception messages in its logs."""

    def emit(self, record):
        if str(record.msg).startswith("WebView2 initialization failed"):
            code = re.search(r"\b0x[0-9a-fA-F]{8}\b", record.msg)
            logger.error("webview2_initialization_failed hresult=%s", code[0] if code else "unknown")
        else:
            logger.log(record.levelno, "webview_event source=%s line=%d",
                       record.module, record.lineno, exc_info=record.exc_info)


def log_path():
    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler):
            return Path(handler.baseFilename)
    return None


def setup_logging():
    """Called both before the Windows runtime imports and in the desktop app."""
    if log_path():
        return
    logger.setLevel(logging.INFO)
    logger.propagate = False
    paths = [LOG_FILE]
    if os.name == "nt":
        try:
            fallback = Path(tempfile.gettempdir()) / LOG_DIR.name / LOG_FILE.name
            paths = [fallback] if os.environ.get("OSEK_LOG_TEMP") == "1" else [LOG_FILE, fallback]
        except OSError:
            pass
    for target in paths:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(target, maxBytes=MAX_BYTES, backupCount=2, encoding="utf-8")
        except OSError:
            continue
        handler.setFormatter(DiagnosticFormatter(
            f"%(asctime)s run={RUN_ID} pid=%(process)d tid=%(thread)d %(levelname)s %(message)s"
        ))
        logger.addHandler(handler)
        break
    else:
        # A read-only profile must not prevent startup or leak errors to stderr.
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())
        return

    logger.info("python_start platform=%s python=%d.%d.%d bits=%d fallback_log=%d",
                sys.platform, *sys.version_info[:3], 64 if sys.maxsize > 2**32 else 32, target != LOG_FILE)

    def uncaught(exc_type, exc_value, traceback):
        logger.error("uncaught_python_error", exc_info=(exc_type, exc_value, traceback))

    def thread_failed(args):
        if args.exc_type is not SystemExit:
            logger.error("uncaught_thread_error", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = uncaught
    threading.excepthook = thread_failed
    if os.name == "nt":
        # Install before importing pywebview so its default stderr handler isn't created.
        webview = logging.getLogger("pywebview")
        webview.propagate = False
        webview.setLevel(logging.WARNING)
        if not any(isinstance(handler, WebViewEvents) for handler in webview.handlers):
            webview.addHandler(WebViewEvents())
