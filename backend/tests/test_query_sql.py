"""Проверка query.sql на подготовленных данных.

Запрос из пункта 4 не просто лежит файлом: он читается отсюда и выполняется. Заодно
зафиксировано поведение на границе окна, чтобы случайная правка >= на > не прошла молча.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from app.core.db import session_scope, transaction
from app.models import MeetingsAttendance, Subscription, User
from app.seed import SYNC_USERS_SEQUENCE

QUERY_PATH = Path(__file__).resolve().parents[2] / "query.sql"


def load_query() -> str:
    """Из файла берётся первый SQL-оператор, пояснительные комментарии отбрасываются."""
    lines = [
        line
        for line in QUERY_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("--")
    ]
    statement, _, _ = "\n".join(lines).partition(";")
    return statement.strip() + ";"


async def seed(users: list[dict]) -> None:
    async with session_scope() as session, transaction(session):
        # Пользователи вставляются отдельным flush: подписки и посещения ссылаются на них
        # внешним ключом, и порядок здесь задаётся явно, а не оставляется на усмотрение ORM.
        session.add_all(User(id=entry["id"], email=f"user{entry['id']}@example.com") for entry in users)
        await session.flush()

        for entry in users:
            if entry.get("subscription"):
                status, days = entry["subscription"]
                session.add(
                    Subscription(
                        user_id=entry["id"],
                        status=status,
                        expires_at=datetime.now(UTC) + timedelta(days=days),
                    )
                )
            for days_ago in entry.get("attendance", []):
                session.add(
                    MeetingsAttendance(user_id=entry["id"], date=date.today() - timedelta(days=days_ago))
                )
        await session.flush()
        await session.execute(text(SYNC_USERS_SEQUENCE))


async def run_query() -> list[int]:
    async with session_scope() as session:
        rows = (await session.execute(text(load_query()))).all()
    return [row.id for row in rows]


async def test_query_file_exists_and_has_single_statement():
    assert QUERY_PATH.exists(), "query.sql должен лежать в корне проекта"
    assert load_query().lower().startswith("select")


async def test_selects_active_subscribers_without_recent_attendance():
    await seed(
        [
            # Подходит: подписка действует, посещений нет вообще.
            {"id": 1, "subscription": ("active", 15)},
            # Не подходит: был на встрече 10 дней назад.
            {"id": 2, "subscription": ("active", 15), "attendance": [10]},
            # Подходит: последнее посещение было 60 дней назад, окно пустое.
            {"id": 3, "subscription": ("active", 15), "attendance": [60, 90]},
            # Не подходит: подписка истекла, хотя статус ещё active.
            {"id": 4, "subscription": ("active", -5)},
            # Не подходит: подписки нет совсем.
            {"id": 5},
            # Не подходит: срок в будущем, но статус не active.
            {"id": 6, "subscription": ("expired", 15)},
        ]
    )

    assert await run_query() == [1, 3]


@pytest.mark.parametrize(
    ("days_ago", "should_be_selected"),
    [
        (-1, True),  # завтра: будущее посещением не считается
        (0, False),  # сегодня — верхняя граница окна, включающая
        (29, False),  # внутри окна
        (30, False),  # ровно нижняя граница, считается посещением
        (31, True),  # за границей окна
    ],
)
async def test_window_boundary(days_ago: int, should_be_selected: bool):
    await seed([{"id": 1, "subscription": ("active", 15), "attendance": [days_ago]}])

    selected = await run_query()
    assert (1 in selected) is should_be_selected


async def test_multiple_attendance_records_do_not_duplicate_user():
    """Несколько посещений у одного пользователя не должны размножать строки в выдаче.

    Это и есть причина использовать NOT EXISTS, а не join с последующей фильтрацией.
    """
    await seed(
        [
            {"id": 1, "subscription": ("active", 15), "attendance": [40, 50, 60, 70]},
            {"id": 2, "subscription": ("active", 15), "attendance": [1, 2, 3, 4]},
        ]
    )

    assert await run_query() == [1]


async def test_attendance_in_the_future_does_not_hide_user():
    """Опечатка в дате не должна навсегда исключать человека из отчёта.

    Без верхней границы окна условие «был за последние 30 дней» для записи с датой
    в будущем выполнялось бы всегда, и пользователь исчезал бы из выдачи насовсем.
    """
    await seed([{"id": 1, "subscription": ("active", 15), "attendance": [-365]}])

    assert await run_query() == [1]


async def test_empty_database_returns_nothing():
    assert await run_query() == []
