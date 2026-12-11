"""Платёж, снимающий отзыв доступа, обязан оставить след.

Статус 'expired' — единственный способ отозвать подписку, который даёт схема задания.
Его ставит человек: возврат, чарджбэк, бан. Очередная оплата возвращает доступ, и это
правильно — деньги пришли, — но решение человека при этом отменяется, а в журнале
остаётся обычная строка «обработано», по которой этого не видно.

Сама арифметика продления разобрана в test_webhook_basic.py: отозванная подписка
не воскресает вместе со своими днями, срок считается заново от текущего момента.
"""

from __future__ import annotations

import asyncio

from app.core.db import session_scope, transaction
from app.repositories.subscription_repository import SubscriptionRepository
from tests.conftest import execute, scalar, webhook_body

REVOKED_NOTE = "revoked_subscription_reactivated"


async def test_reactivating_a_revoked_subscription_is_flagged(client, user):
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await execute("UPDATE subscriptions SET status = 'expired' WHERE user_id = 42")

    response = await client.post("/webhook/payment", json=webhook_body("p-2"))

    assert response.json()["status"] == "processed"
    notes = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert notes == [REVOKED_NOTE]


async def test_ordinary_extension_is_not_flagged(client, user):
    """Обратная сторона: сигнал, звучащий в штатном режиме, перестаёт быть сигналом.

    Без этой проверки мутация «ставить отметку всегда» не уронила бы ни одного теста,
    а фильтр «только с ошибками» в админке перестал бы что-либо выделять — под него
    попадало бы каждое успешное продление.
    """
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await client.post("/webhook/payment", json=webhook_body("p-2"))

    notes = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert notes == []


async def test_first_subscription_of_a_user_is_not_flagged(client, user):
    """Подписки не было вовсе — значит, и отзыва не было: отмечать нечего."""
    await client.post("/webhook/payment", json=webhook_body())

    notes = await scalar("SELECT data_errors FROM webhook_events")
    assert notes == []


async def test_flagged_event_is_findable_by_the_errors_filter(client, user, auth_headers):
    """Отметка бесполезна, если её нельзя найти: оператор ищет фильтром, а не глазами."""
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await execute("UPDATE subscriptions SET status = 'expired' WHERE user_id = 42")
    await client.post("/webhook/payment", json=webhook_body("p-2"))

    found = await client.post("/webhook_events/filter", json={"has_errors": True}, headers=auth_headers)

    assert found.json()["pagination"]["items"] == 1
    assert found.json()["collection"][0]["data_errors"] == [REVOKED_NOTE]


async def test_note_does_not_leak_to_the_bank(client, user):
    """Ручка открыта без аутентификации: наши внутренние решения в ответ не уходят."""
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await execute("UPDATE subscriptions SET status = 'expired' WHERE user_id = 42")

    response = await client.post("/webhook/payment", json=webhook_body("p-2"))

    assert response.json()["errors"] == []
    assert REVOKED_NOTE not in response.text


async def test_duplicate_does_not_report_revoked_access_as_open(client, user):
    """Отозванный доступ нельзя описывать датой, до которой он якобы открыт.

    «Подписка действует» в этом проекте означает status='active' и срок в будущем —
    так считает и query.sql, и фильтр в админке. Ответ вебхука смотрел только на дату,
    и по погашенной подписке со сроком на год вперёд сообщал банку «открыт до 2027 года»,
    то есть прямо противоположное тому, что решил человек.
    """
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await execute("UPDATE subscriptions SET status = 'expired', expires_at = now() + interval '300 days'")

    repeat = await client.post("/webhook/payment", json=webhook_body("p-1"))

    assert repeat.json()["status"] == "duplicate"
    assert repeat.json()["subscription_expires_at"] is None, "отозванный доступ выдан за действующий"
    # Наружу причина не уходит — это наше внутреннее решение, — но в журнале она есть.
    assert repeat.json()["errors"] == []
    notes = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert notes == ["subscription_revoked"]


async def test_duplicate_on_a_live_subscription_still_reports_the_date(client, user):
    """Обратная сторона: у действующей подписки дата обязана возвращаться."""
    await client.post("/webhook/payment", json=webhook_body("p-1"))

    repeat = await client.post("/webhook/payment", json=webhook_body("p-1"))

    assert repeat.json()["subscription_expires_at"] is not None
    assert await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1") == []


async def test_revocation_is_noticed_by_exactly_one_payment(client, user):
    """Отметка ставится один раз, даже когда платежи идут одновременно.

    Признак отзыва читается перед продлением, и без блокировки строки второй платёж
    успевает увидеть статус 'expired' до того, как первый его снимет: одно снятие отзыва
    превращается в несколько записей в журнале, и оператор разбирает событие, которого
    не было.

    Гонка здесь строится вручную, а не пятью параллельными запросами: те идут по одному
    циклу событий и почти всегда успевают разойтись сами, поэтому такой тест проходил бы
    и без блокировки. Тут первая транзакция намеренно удерживается открытой, пока вторая
    пытается прочитать ту же строку.
    """
    await client.post("/webhook/payment", json=webhook_body("p-0"))
    await execute("UPDATE subscriptions SET status = 'expired' WHERE user_id = 42")

    async def extend(session):
        async with transaction(session):
            return await SubscriptionRepository(session).activate_or_extend(user_id=42, period_days=30)

    async with session_scope() as first_session, session_scope() as second_session:
        async with transaction(first_session):
            first = await SubscriptionRepository(first_session).activate_or_extend(user_id=42, period_days=30)
            # Транзакция ещё открыта: вторая обязана ждать на блокировке, а не читать
            # устаревший статус.
            second_call = asyncio.create_task(extend(second_session))
            await asyncio.sleep(0.3)
            assert not second_call.done(), "вторая транзакция не стала ждать первую"

        second = await second_call

    assert first.revoked_before is True, "первый платёж обязан заметить отзыв"
    assert second.revoked_before is False, "второй платёж отметил уже снятый отзыв"
