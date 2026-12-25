"""Shared logging for XBass.

One application log (``xbass.log``, INFO and above) and one error log
(``xbass.err.log``, ERROR and above with full tracebacks).  The launcher, the
backend and the component installer all append to the same two files so a
user only needs to send ``xbass.err.log`` when reporting a failure.

Per-project ``job.log`` files stay under ``data/output/projects/<id>/`` for
the in-app job log panel; they are task data, not application logs.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
from pathlib import Path

APP_LOG_NAME = "xbass.log"
ERROR_LOG_NAME = "xbass.err.log"
MAX_BYTES = 5_000_000
BACKUP_COUNT = 3

_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-5s [%(name)s] %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_HANDLER_MARK = "_xbass_log_handler"
_QUIET_LOGGERS = (
    "httpx",
    "httpx2",
    "httpcore",
    "httpcore2",
    "huggingface_hub",
    "urllib3",
    "filelock",
    "asyncio",
)


def log_paths(logs_dir: Path) -> tuple[Path, Path]:
    """Return ``(app_log, error_log)`` paths inside ``logs_dir``."""
    return Path(logs_dir) / APP_LOG_NAME, Path(logs_dir) / ERROR_LOG_NAME


def _console_enabled(console: bool | None) -> bool:
    if console is not None:
        return bool(console)
    raw = (os.environ.get("XBASS_LOG_CONSOLE") or "").strip().lower()
    if raw:
        return raw not in {"0", "false", "no", "off"}
    return True


def setup_logging(
    logs_dir: Path, *, console: bool | None = None
) -> tuple[Path, Path]:
    """Configure the root logger and uvicorn loggers to write the two logs.

    Safe to call more than once in the same process; previously installed
    handlers are replaced instead of duplicated.
    """
    logs_dir = Path(logs_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)
    app_path, err_path = log_paths(logs_dir)
    formatter = logging.Formatter(_FORMAT, datefmt=_DATE_FORMAT)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARK, False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass

    app_handler = logging.handlers.RotatingFileHandler(
        app_path,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    app_handler.setLevel(logging.INFO)
    app_handler.setFormatter(formatter)
    setattr(app_handler, _HANDLER_MARK, True)

    err_handler = logging.handlers.RotatingFileHandler(
        err_path,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    err_handler.setLevel(logging.ERROR)
    err_handler.setFormatter(formatter)
    setattr(err_handler, _HANDLER_MARK, True)

    root.addHandler(app_handler)
    root.addHandler(err_handler)

    if _console_enabled(console) and sys.stderr is not None:
        stream_handler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(logging.INFO)
        stream_handler.setFormatter(formatter)
        setattr(stream_handler, _HANDLER_MARK, True)
        root.addHandler(stream_handler)

    # Uvicorn installs its own handlers before importing the app; replace them
    # so access/error/startup lines land in xbass.log / xbass.err.log too.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
        uv_logger.setLevel(logging.INFO)
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    return app_path, err_path


def read_tail(path: Path, lines: int = 40) -> str:
    """Return the last ``lines`` lines of ``path`` (empty if unreadable)."""
    try:
        content = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:  # noqa: BLE001
        return ""
    return "\n".join(content[-lines:])
