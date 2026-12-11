"""Свойства, которые даёт сам контекст транзакции.

Их легко считать самоочевидными и потому не проверять. Между тем обе строки ``SET LOCAL``
можно было удалить, не уронив ни одного теста, — при том что README называет их несущими:
без ``lock_timeout`` одна залипшая транзакция выедает пул соединений, и сервис ложится
целиком из-за одной строки.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import session_scope, transaction


async def test_transaction_limits_statement_and_lock_time():
    """Ноль в Postgres означает «без ограничения», то есть ровно отсутствие страховки.

    Здесь проверяется сам факт ограничения, а совпадение с настройками — тестом ниже.
    """
    async with session_scope() as session, transaction(session):
        statement_timeout = (
            await session.execute(text("SELECT current_setting('statement_timeout')"))
        ).scalar_one()
        lock_timeout = (await session.execute(text("SELECT current_setting('lock_timeout')"))).scalar_one()
    assert statement_timeout != "0", "запрос без предела по времени займёт соединение навсегда"
    assert lock_timeout != "0", "ожидание блокировки без предела выедает пул соединений"


async def test_timeouts_match_the_settings():
    """Значения именно те, что заданы настройками, а не какие-нибудь."""
    settings = get_settings()

    async with session_scope() as session, transaction(session):
        # epoch, а не milliseconds: extract(milliseconds …) отдаёт поле секунд, умноженное
        # на тысячу, а не всю длительность. На дефолтных пяти секундах разницы не видно —
        # Postgres показывает «5s», и тест сходится случайно, — но при 60000 он покажет
        # «1min», и milliseconds вернёт ноль на полностью исправной настройке.
        statement_ms = (
            await session.execute(
                text("SELECT extract(epoch from current_setting('statement_timeout')::interval) * 1000")
            )
        ).scalar_one()
        lock_ms = (
            await session.execute(
                text("SELECT extract(epoch from current_setting('lock_timeout')::interval) * 1000")
            )
        ).scalar_one()

    assert int(statement_ms) == settings.statement_timeout_ms
    assert int(lock_ms) == settings.lock_timeout_ms


async def test_transaction_refuses_to_nest():
    """Вложенный вызов — это молча потерянный коммит, поэтому он запрещён явно.

    Транзакция открывается неявно при первом же чтении, и запрос, сделанный перед блоком,
    попадал бы в чужую транзакцию. Охранник превращает эту ошибку в отказ на месте,
    а не в расследование по несогласованным данным.
    """
    async with session_scope() as session, transaction(session):
        with pytest.raises(RuntimeError, match="уже открыта транзакция"):
            async with transaction(session):
                pass
