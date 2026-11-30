"""Structured rotating logs with defense-in-depth secret redaction."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import shutil
import sys
import tempfile
import threading
import traceback
from collections.abc import Mapping, MutableMapping, Sequence
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .constants import ERROR_LOG_FILENAME, LOG_FILENAME
from .paths import AppPaths

REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"(?:^|[_-])(?:authorization|cookie|password|passwd|secret|token|api[_-]?key|session|credential|proxy[_-]?password)(?:$|[_-])",
    re.I,
)
_HEADER_PATTERN = re.compile(
    r"(?im)\b(authorization|proxy-authorization|cookie|set-cookie)\s*([:=])\s*([^\r\n]+)"
)
_QUERY_PATTERN = re.compile(
    r"(?i)([?&](?:access_token|auth|authorization|cookie|key|password|signature|sig|token|api_key|session)[^=&#\s]*=)([^&#\s]+)"
)
_JSON_PATTERN = re.compile(
    r"""(?i)(["'](?:authorization|cookie|password|passwd|secret|token|api[_-]?key|session|credential)["']\s*:\s*["'])(.*?)(["'])"""
)
_CLI_PATTERN = re.compile(
    r"(?i)(--(?:password|video-password|username|add-header|proxy)\s+)(?:\"[^\"]*\"|'[^']*'|\S+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{6,}")

_STANDARD_RECORD_FIELDS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
    }
)


def redact_text(value: str) -> str:
    """Remove common credential forms while preserving diagnostic context."""

    sanitized = _HEADER_PATTERN.sub(
        lambda match: f"{match.group(1)}{match.group(2)} {REDACTED}", value
    )
    sanitized = _QUERY_PATTERN.sub(lambda match: f"{match.group(1)}{REDACTED}", sanitized)
    sanitized = _JSON_PATTERN.sub(
        lambda match: f"{match.group(1)}{REDACTED}{match.group(3)}", sanitized
    )
    sanitized = _CLI_PATTERN.sub(lambda match: f"{match.group(1)}{REDACTED}", sanitized)
    return _BEARER_PATTERN.sub(lambda match: f"{match.group(1)} {REDACTED}", sanitized)


def redact_sensitive(value: Any) -> Any:
    """Recursively produce a JSON-friendly value with sensitive fields hidden."""

    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, bytes):
        return redact_text(value.decode("utf-8", errors="replace"))
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            result[name] = REDACTED if _SENSITIVE_KEY.search(name) else redact_sensitive(item)
        return result
    if isinstance(value, tuple):
        return tuple(redact_sensitive(item) for item in value)
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, set):
        return sorted((redact_sensitive(item) for item in value), key=str)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(repr(value))


class RedactingFilter(logging.Filter):
    """Sanitize records before any configured handler sees them."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_sensitive(record.msg)
        arguments: Any = record.args
        if isinstance(arguments, dict):
            record.args = {str(key): redact_sensitive(item) for key, item in arguments.items()}
        elif isinstance(arguments, tuple):
            record.args = tuple(redact_sensitive(item) for item in arguments)
        for key in tuple(record.__dict__):
            if key not in _STANDARD_RECORD_FIELDS:
                record.__dict__[key] = (
                    REDACTED
                    if _SENSITIVE_KEY.search(key)
                    else redact_sensitive(record.__dict__[key])
                )
        return True


class JsonFormatter(logging.Formatter):
    """One-JSON-object-per-line formatter for machine and human diagnostics."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, timezone.utc).isoformat(
            timespec="milliseconds"
        )
        event: dict[str, Any] = {
            "timestamp": timestamp.replace("+00:00", "Z"),
            "level": record.levelname,
            "pid": record.process,
            "logger": record.name,
            "message": redact_text(record.getMessage()),
        }
        if record.funcName:
            event["source"] = {
                "module": record.module,
                "function": record.funcName,
                "line": record.lineno,
            }
        context: dict[str, Any] = {}
        for key, value in record.__dict__.items():
            if key not in _STANDARD_RECORD_FIELDS and not key.startswith("_"):
                context[key] = redact_sensitive(value)
        if context:
            event["context"] = context
        if record.exc_info:
            detail = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            event["exception"] = redact_text(detail)
        if record.stack_info:
            event["stack"] = redact_text(record.stack_info)
        return json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=_json_default)


class StructuredLoggerAdapter(logging.LoggerAdapter[logging.Logger]):
    """Logger adapter that keeps structured context in ``LogRecord`` extras."""

    def process(
        self, msg: object, kwargs: MutableMapping[str, Any]
    ) -> tuple[object, MutableMapping[str, Any]]:
        supplied = kwargs.get("extra", {})
        merged = dict(self.extra or {})
        if isinstance(supplied, Mapping):
            merged.update(supplied)
        kwargs["extra"] = redact_sensitive(merged)
        return msg, kwargs


def configure_logging(
    destination: AppPaths | str | os.PathLike[str],
    *,
    level: int | str = logging.INFO,
    filename: str = LOG_FILENAME,
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 5,
    console: bool = True,
) -> Path:
    """Configure MediaForge logging and return the active JSON log path.

    Repeated calls safely replace only handlers created by this function.
    """

    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    if backup_count < 0:
        raise ValueError("backup_count cannot be negative")
    log_dir = destination.log_dir if isinstance(destination, AppPaths) else Path(destination)
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_path = log_dir / filename

    logger = logging.getLogger("mediaforge")
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        if getattr(handler, "_mediaforge_managed", False):
            logger.removeHandler(handler)
            handler.close()

    redactor = RedactingFilter()
    file_handler = logging.handlers.RotatingFileHandler(
        log_path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
        delay=True,
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(JsonFormatter())
    file_handler.addFilter(redactor)
    file_handler._mediaforge_managed = True  # type: ignore[attr-defined]
    logger.addHandler(file_handler)

    error_log_path = log_dir / ERROR_LOG_FILENAME
    error_handler = logging.handlers.RotatingFileHandler(
        error_log_path,
        maxBytes=min(max_bytes, 2 * 1024 * 1024),
        backupCount=min(backup_count, 3),
        encoding="utf-8",
        delay=True,
    )
    error_handler.setLevel(logging.WARNING)
    error_handler.setFormatter(JsonFormatter())
    error_handler.addFilter(redactor)
    error_handler._mediaforge_managed = True  # type: ignore[attr-defined]
    error_handler._mediaforge_errors_only = True  # type: ignore[attr-defined]
    logger.addHandler(error_handler)

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")
        )
        console_handler.addFilter(redactor)
        console_handler._mediaforge_managed = True  # type: ignore[attr-defined]
        logger.addHandler(console_handler)

    _restrict_file(log_path)
    _restrict_file(error_log_path)
    return log_path


_EXCEPTION_HOOKS_INSTALLED = False


def install_exception_hooks(logger_name: str = "mediaforge.crash") -> None:
    """Install idempotent sys & threading uncaught exception hooks writing to log."""
    global _EXCEPTION_HOOKS_INSTALLED
    if _EXCEPTION_HOOKS_INSTALLED:
        return
    _EXCEPTION_HOOKS_INSTALLED = True

    crash_logger = logging.getLogger(logger_name)
    prev_sys_hook = sys.excepthook
    prev_threading_hook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type: type[BaseException], exc_value: BaseException, exc_tb: Any) -> None:
        if not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            crash_logger.critical(
                "Uncaught exception in main/GUI thread",
                exc_info=(exc_type, exc_value, exc_tb),
            )
        if prev_sys_hook is not None:
            prev_sys_hook(exc_type, exc_value, exc_tb)

    def _thread_hook(args: Any) -> None:
        exc_type = getattr(args, "exc_type", None)
        if exc_type is not None and not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            thread_obj = getattr(args, "thread", None)
            thread_name = getattr(thread_obj, "name", "unknown")
            crash_logger.critical(
                "Uncaught exception in worker thread %s",
                thread_name,
                exc_info=(exc_type, getattr(args, "exc_value", None), getattr(args, "exc_traceback", None)),
            )
        if prev_threading_hook is not None:
            prev_threading_hook(args)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def get_logger(name: str | None = None, **context: Any) -> logging.Logger | StructuredLoggerAdapter:
    """Return a package logger, optionally bound to structured context."""

    logger_name = (
        "mediaforge"
        if not name
        else (name if name.startswith("mediaforge") else f"mediaforge.{name}")
    )
    logger = logging.getLogger(logger_name)
    if context:
        return StructuredLoggerAdapter(logger, redact_sensitive(context))
    return logger


def log_event(
    logger: logging.Logger | logging.LoggerAdapter[Any],
    level: int,
    event: str,
    message: str,
    **context: Any,
) -> None:
    """Emit a consistently shaped structured event."""

    logger.log(level, message, extra={"event": event, **redact_sensitive(context)})


def export_sanitized_logs(
    sources: Sequence[str | os.PathLike[str]], destination: str | os.PathLike[str]
) -> Path:
    """Atomically export readable log files after applying redaction again."""

    destination_path = Path(destination)
    destination_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=destination_path.parent,
            prefix=f".{destination_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary_path = Path(output.name)
            _restrict_file(temporary_path)
            for source_value in sources:
                source = Path(source_value)
                if not source.is_file():
                    continue
                output.write(f"===== {source.name} =====\n")
                with source.open("r", encoding="utf-8", errors="replace") as input_file:
                    for line in input_file:
                        output.write(redact_text(line.rstrip("\r\n")) + "\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_path, destination_path)
        _restrict_file(destination_path)
        return destination_path
    except BaseException:
        if temporary_path is not None:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)
        raise


def iter_log_files(log_path: str | os.PathLike[str]) -> list[Path]:
    """Return the active rotating log set, newest active file first."""

    path = Path(log_path)
    candidates = [path]
    index = 1
    while (rotated := path.with_name(f"{path.name}.{index}")).is_file():
        candidates.append(rotated)
        index += 1
    return [candidate for candidate in candidates if candidate.is_file()]


def disk_space_for_logs(path: str | os.PathLike[str]) -> int:
    """Return free bytes on the volume containing a log directory."""

    return shutil.disk_usage(Path(path)).free


def _json_default(value: object) -> str:
    return redact_text(repr(value))


def _restrict_file(path: Path) -> None:
    if not path.exists():
        return
    with suppress(OSError):
        path.chmod(0o600)


__all__ = [
    "REDACTED",
    "JsonFormatter",
    "RedactingFilter",
    "StructuredLoggerAdapter",
    "configure_logging",
    "disk_space_for_logs",
    "export_sanitized_logs",
    "get_logger",
    "install_exception_hooks",
    "iter_log_files",
    "log_event",
    "redact_sensitive",
    "redact_text",
]
