"""Подключение к базе и единая точка входа в транзакции.

Транзакция заводится в одном месте намеренно: так у всех бизнес-операций одинаковые таймауты
и невозможна ситуация, когда кто-то открыл транзакцию «по-своему» и забыл ограничить ожидание
блокировки.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg.exceptions
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            pool_size=10,
            max_overflow=20,
            echo=False,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


async def dispose_engine() -> None:
    """Закрыть пул. Нужно при остановке приложения и между тестовыми прогонами."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


def is_permanent_data_error(error: DBAPIError) -> bool:
    """Отказала ли база из-за самого значения, а не из-за временных обстоятельств.

    Разница определяет ответ банку. Постоянный отказ — это «не присылай больше»,
    временный — «повтори». Ошибиться дорого в обе стороны: на первом банк уходит
    в бесконечный ретрай, на втором мы теряем платёж, сказав «всё в порядке».

    Проверять тип исключения на верхнем уровне бесполезно: диалект asyncpg заворачивает
    и ошибку данных, и обрыв соединения в один и тот же ``sqlalchemy.exc.DBAPIError``,
    а ``sqlalchemy.exc.DataError`` не выставляет вовсе. Настоящий класс лежит глубже,
    в ``__cause__`` обёртки драйвера.

    Неопознанное считается временным намеренно: лишний ретрай дешевле потерянных денег.
    """
    if error.connection_invalidated:
        return False

    cause = getattr(error.orig, "__cause__", None)
    return isinstance(cause, asyncpg.exceptions.DataError)


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Сессия без открытой транзакции. Транзакцию открывает вызывающий код через transaction()."""
    factory = get_session_factory()
    async with factory() as session:
        yield session


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Транзакция с ограничением времени запроса и ожидания блокировки.

    Коммит на выходе, откат при любом исключении. Внутрь этого блока не должно попадать
    ни одного обращения во внешний мир: сетевой вызов внутри транзакции держит соединение
    с базой на время чужого таймаута.
    """
    settings = get_settings()
    if session.in_transaction():
        # Транзакция открывается неявно при первом же чтении, поэтому запросы, которые должны
        # попасть в общий коммит, нужно делать внутри этого блока, а не перед ним.
        raise RuntimeError("На сессии уже открыта транзакция. Перенесите чтение внутрь блока transaction().")
    async with session.begin():
        # SET LOCAL не принимает bind-параметры, поэтому значения приводятся к int явно.
        await session.execute(text(f"SET LOCAL statement_timeout = {int(settings.statement_timeout_ms)}"))
        await session.execute(text(f"SET LOCAL lock_timeout = {int(settings.lock_timeout_ms)}"))
        yield session
