"""Structured logging configuration using structlog.

Calling ``setup_logging`` once at process start-up configures *both*
structlog and stdlib ``logging`` so that every ``logging.getLogger(__name__)``
call throughout the codebase automatically emits structured output.
"""

from __future__ import annotations

import logging
import sys

import structlog


def setup_logging(
    service: str,
    *,
    json_output: bool = True,
    level: int = logging.INFO,
) -> None:
    """Configure structlog + stdlib logging for the given *service*.

    Parameters
    ----------
    service:
        Name injected into every log record (e.g. ``"listener"``).
    json_output:
        ``True`` → JSON renderer (production), ``False`` → coloured console
        renderer (development).
    level:
        Root log level.  Defaults to ``INFO``.
    """

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
    ]

    if json_output:
        renderer: structlog.types.Processor = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            _add_service(service),
            renderer,
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Quiet noisy third-party loggers
    for name in ("telethon", "aiogram", "sqlalchemy.engine", "celery"):
        logging.getLogger(name).setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def _add_service(service: str) -> structlog.types.Processor:
    """Return a processor that injects ``service`` into every event dict."""

    def processor(
        logger: object, method_name: str, event_dict: structlog.types.EventDict
    ) -> structlog.types.EventDict:
        event_dict["service"] = service
        return event_dict

    return processor
