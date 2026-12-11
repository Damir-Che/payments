"""Демонстрационные данные.

Пример из задания использует user_id = 42. Без этого пользователя первый же запрос
из Swagger вернул бы отказ, и знакомство с сервисом началось бы с недоумения. Поэтому
при запуске через docker compose пара пользователей заводится автоматически.

Скрипт идемпотентный: повторный запуск ничего не ломает и не плодит дублей.
Включается переменной SEED_DEMO_DATA, по умолчанию выключен.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.db import dispose_engine, session_scope, transaction
from app.core.logging import get_logger
from app.models import MeetingsAttendance, Subscription, SubscriptionStatus, User

log = get_logger(__name__)

DEMO_USERS = [
    (42, "user42@example.com"),
    (43, "user43@example.com"),
    (44, "user44@example.com"),
]

# Посещения встреч, чтобы query.sql возвращал осмысленный результат:
# 43 был недавно и в выборку не попадёт, 44 был давно и попадёт.
DEMO_ATTENDANCE = [(43, 3), (43, 12), (44, 55)]

# Подписки для тех же двоих. Без них query.sql на свежем стенде возвращает пустоту —
# он соединяется с subscriptions, — и комментарий выше обещал то, чего не происходило:
# посещения были, а подписок, по которым идёт отбор, не было ни одной.
# 42 остаётся без подписки намеренно: он из примера в задании, и первый же вебхук
# из Swagger должен её завести, а не «продлить уже имеющуюся».
DEMO_SUBSCRIPTIONS = [43, 44]

# Пользователи с явными id не двигают последовательность, и следующий INSERT без id
# попробует занять уже занятый номер. Выражение одно на всех, кто вставляет id вручную,
# включая тестовую обвязку: две отдельные починки одного и того же разъехались бы.
SYNC_USERS_SEQUENCE = "SELECT setval('users_id_seq', GREATEST((SELECT max(id) FROM users), 1))"


async def seed() -> None:
    async with session_scope() as session, transaction(session):
        await session.execute(
            pg_insert(User)
            .values([{"id": user_id, "email": email} for user_id, email in DEMO_USERS])
            .on_conflict_do_nothing(index_elements=[User.id])
        )

        await session.execute(text(SYNC_USERS_SEQUENCE))

        await session.execute(
            pg_insert(Subscription)
            .values(
                [
                    {
                        "user_id": user_id,
                        "status": SubscriptionStatus.ACTIVE,
                        "expires_at": datetime.now(UTC) + timedelta(days=30),
                    }
                    for user_id in DEMO_SUBSCRIPTIONS
                ]
            )
            .on_conflict_do_nothing(index_elements=[Subscription.user_id])
        )

        existing = (await session.execute(text("SELECT count(*) FROM meetings_attendance"))).scalar_one()
        if not existing:
            session.add_all(
                MeetingsAttendance(user_id=user_id, date=date.today() - timedelta(days=days_ago))
                for user_id, days_ago in DEMO_ATTENDANCE
            )

    log.info("seed.completed", users=len(DEMO_USERS), subscriptions=len(DEMO_SUBSCRIPTIONS))


def main() -> None:
    asyncio.run(_run())


async def _run() -> None:
    try:
        await seed()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    main()
