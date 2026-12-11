"""Структурные логи.

Логи пишутся в JSON и всегда несут request_id. Когда через полгода придёт вопрос «что было
с платежом abc-123», по нему можно поднять всю цепочку одним grep, а не собирать её из
разрозненных текстовых строк.
"""

from __future__ import annotations

import logging
import sys
from contextvars import ContextVar

import structlog

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)


def _add_request_id(_logger, _method_name, event_dict):
    request_id = request_id_var.get()
    if request_id:
        event_dict["request_id"] = request_id
    return event_dict


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    # getattr по имени атрибута модуля: LOG_LEVEL=root вернул бы не число, а объект,
    # и настройка структурного логгера упала бы при старте. Берём только целые.
    named = getattr(logging, level.upper(), logging.INFO)
    resolved_level = named if isinstance(named, int) else logging.INFO
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=resolved_level)

    renderer = structlog.processors.JSONRenderer() if json_output else structlog.dev.ConsoleRenderer()

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_request_id,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(resolved_level),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.BoundLogger:
    """Логгер модуля.

    Тип возврата указан явно: без него каждый ``log`` в проекте становится ``Any``,
    и любая опечатка в имени поля или метода проходит молча.

    Тип именно ``structlog.BoundLogger``, а не ``structlog.stdlib.BoundLogger``:
    настройка ниже собирает логгер через ``make_filtering_bound_logger``, и объект
    к иерархии stdlib не относится. Обещать её значило бы описать читателю не тот
    интерфейс, который он получит.
    """
    return structlog.get_logger(name)
