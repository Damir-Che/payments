"""Общая обвязка тестов.

Тесты идут против настоящего Postgres, а не против моков. Иначе они не доказывают ничего:
и идемпотентность, и атомарность здесь обеспечивает база, а мок покажет ровно то поведение,
которое мы в него заложили.

Схема накатывается той же миграцией Alembic, что уедет в прод, поэтому заодно проверяется
и она сама.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

BACKEND_DIR = Path(__file__).resolve().parents[1]

# Переменные окружения выставляются до импорта приложения: настройки читаются один раз
# и кешируются, поэтому подменить их позже уже не выйдет.
# 5433 — порт, на котором базу публикует docker-compose. Наружу он вынесен на нестандартный
# номер намеренно: 5432 у бэкенд-инженера почти всегда занят локальным Postgres.
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:password@127.0.0.1:5433/subscriptions_test",
)
os.environ.setdefault("ENV", "test")
os.environ.setdefault("LOG_LEVEL", "WARNING")

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import dispose_engine, session_scope, transaction  # noqa: E402
from app.models import User  # noqa: E402
from app.seed import SYNC_USERS_SEQUENCE  # noqa: E402

TABLES_TO_CLEAN = "webhook_events, payments, subscriptions, meetings_attendance, users"


def _plain_dsn() -> str:
    """DSN без диалекта SQLAlchemy: asyncpg подключается напрямую."""
    return get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://")


def _refuse_non_test_database() -> None:
    """Не дать прогону снести схему базы, которая не является тестовой.

    Обвязка ниже делает ``DROP SCHEMA public CASCADE``. Имя базы берётся из окружения
    через ``setdefault``, то есть уже экспортированный ``DATABASE_URL`` побеждает — а README
    в одном разделе предлагает экспортировать боевой адрес, в соседнем запустить ``make test``.
    Одна сессия терминала, и данных нет.

    Стоимость проверки — одна строка, цена её отсутствия — рабочая база.
    """
    name = urlsplit(get_settings().database_url).path.lstrip("/")
    if "test" not in name.lower():
        raise RuntimeError(
            f"Тесты удаляют схему целиком, а DATABASE_URL указывает на базу '{name}'. "
            "В имени тестовой базы должно быть 'test'. Если это действительно она — "
            "переименуйте; если нет — вы только что не потеряли данные."
        )


async def _create_database_if_absent() -> None:
    """Завести тестовую базу, если её ещё нет.

    ``docker compose up`` создаёт одну базу — рабочую. Тесты идут в соседнюю, и без этого
    шага ``make test`` на чистой машине падал с ``InvalidCatalogNameError`` — то есть
    проверяющий не мог прогнать тесты, на которые ссылается половина README. В CI это
    не всплывало: там сервис-контейнер сразу называется тестовой базой.
    """
    dsn = _plain_dsn()
    name = urlsplit(dsn).path.lstrip("/")
    try:
        conn = await asyncpg.connect(dsn)
    except asyncpg.exceptions.InvalidCatalogNameError:
        pass
    else:
        await conn.close()
        return

    # Подключаемся к служебной базе, которая есть в любом Postgres, и заводим свою.
    admin = await asyncpg.connect(dsn.rsplit("/", 1)[0] + "/postgres")
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    """Чистая схема и накатанные миграции один раз на весь прогон."""
    _refuse_non_test_database()

    async def reset_schema() -> None:
        await _create_database_if_absent()
        conn = await asyncpg.connect(_plain_dsn())
        try:
            await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        finally:
            await conn.close()

    asyncio.run(reset_schema())

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(config, "head")


@pytest.fixture(autouse=True)
async def clean_tables(migrated_database):
    """Каждый тест стартует на пустых таблицах.

    После теста пул соединений закрывается: pytest-asyncio даёт каждому тесту свой цикл
    событий, а соединение asyncpg привязано к тому циклу, в котором было открыто.
    """
    async with session_scope() as session, transaction(session):
        await session.execute(text(f"TRUNCATE {TABLES_TO_CLEAN} RESTART IDENTITY CASCADE"))
    yield
    await dispose_engine()


@pytest.fixture
async def client() -> httpx.AsyncClient:
    from app.main import app

    # raise_app_exceptions=False, чтобы получить настоящий ответ 500, а не исключение:
    # поведение при сбое — часть проверяемого контракта.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
def auth_headers() -> dict:
    """Заголовок с админ-токеном. Одна фикстура на весь набор.

    Раньше она была скопирована байт в байт в трёх файлах: сменить способ авторизации
    значило бы найти все копии, а найти их можно только помня, что они есть.
    """
    return {"Authorization": f"Bearer {get_settings().admin_token}"}


@pytest.fixture
async def user() -> User:
    """Пользователь из примера в задании."""
    async with session_scope() as session, transaction(session):
        created = User(id=42, email="user42@example.com")
        session.add(created)
        await session.flush()
        # Последовательность подтягивается вперёд, иначе следующий INSERT без явного id
        # попробует занять уже использованный.
        await session.execute(text(SYNC_USERS_SEQUENCE))
        return created


async def create_user(user_id: int, email: str | None = None) -> None:
    async with session_scope() as session, transaction(session):
        session.add(User(id=user_id, email=email or f"user{user_id}@example.com"))
        await session.flush()
        await session.execute(text(SYNC_USERS_SEQUENCE))


async def fetch_one(sql: str, **params):
    async with session_scope() as session:
        return (await session.execute(text(sql), params)).first()


async def scalar(sql: str, **params):
    async with session_scope() as session:
        return (await session.execute(text(sql), params)).scalar()


async def execute(sql: str, **params) -> None:
    """Изменить данные в обход приложения — чтобы подготовить состояние для проверки."""
    async with session_scope() as session, transaction(session):
        await session.execute(text(sql), params)


def webhook_body(payment_id: str = "abc-123", user_id: int = 42, **overrides) -> dict:
    body = {"payment_id": payment_id, "user_id": user_id, "amount": 4900, "status": "CONFIRMED"}
    body.update(overrides)
    return body
