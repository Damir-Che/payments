"""Одновременные уведомления.

Это главный тест по требованию 2. Последовательный повтор ловится обычной проверкой
«такой платёж уже есть». Одновременный ей не ловится вообще: между чтением и записью
есть окно, и оба запроса успевают увидеть пустую таблицу.

Поэтому уникальность вынесена в базу, а вставка идёт через ON CONFLICT DO NOTHING.
Тест доказывает, что это работает, а не что мы так задумали.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from tests.conftest import create_user, fetch_one, scalar, webhook_body

CONCURRENT_REQUESTS = 10


async def test_simultaneous_identical_webhooks_create_single_payment(client, user):
    responses = await asyncio.gather(
        *(client.post("/webhook/payment", json=webhook_body()) for _ in range(CONCURRENT_REQUESTS))
    )

    assert all(response.status_code == 200 for response in responses)

    statuses = [response.json()["status"] for response in responses]
    assert statuses.count("processed") == 1, "платёж должен быть проведён ровно один раз"
    assert statuses.count("duplicate") == CONCURRENT_REQUESTS - 1

    assert await scalar("SELECT count(*) FROM payments") == 1
    # Все запросы дошли до журнала: ни одно обращение банка не потерялось.
    assert await scalar("SELECT count(*) FROM webhook_events") == CONCURRENT_REQUESTS


async def test_simultaneous_identical_webhooks_extend_subscription_once(client, user):
    await asyncio.gather(
        *(client.post("/webhook/payment", json=webhook_body()) for _ in range(CONCURRENT_REQUESTS))
    )

    expires_at = await scalar("SELECT expires_at FROM subscriptions WHERE user_id = 42")
    expected = datetime.now(UTC) + timedelta(days=30)

    assert abs((expires_at - expected).total_seconds()) < 60, "подписка продлена больше одного раза"


async def test_simultaneous_different_payments_of_same_user_all_count(client, user):
    """Гонка, про которую в задании не спрашивают, но которая есть в проде.

    Пять разных платежей одного пользователя приходят одновременно. При схеме
    «прочитал expires_at, посчитал, записал» часть продлений потерялась бы: все пять
    прочитали бы одно и то же значение. Арифметика вынесена в SQL, поэтому каждое
    продление учитывается.
    """
    payments_count = 5
    responses = await asyncio.gather(
        *(client.post("/webhook/payment", json=webhook_body(f"p-{index}")) for index in range(payments_count))
    )

    assert [response.json()["status"] for response in responses] == ["processed"] * payments_count
    assert await scalar("SELECT count(*) FROM payments") == payments_count

    expires_at = await scalar("SELECT expires_at FROM subscriptions WHERE user_id = 42")
    expected = datetime.now(UTC) + timedelta(days=30 * payments_count)

    assert abs((expires_at - expected).total_seconds()) < 60, (
        "часть продлений потерялась: классическое потерянное обновление"
    )


async def test_simultaneous_payments_of_different_users_do_not_interfere(client, user):
    await create_user(43)
    await create_user(44)

    await asyncio.gather(
        client.post("/webhook/payment", json=webhook_body("p-42", user_id=42)),
        client.post("/webhook/payment", json=webhook_body("p-43", user_id=43)),
        client.post("/webhook/payment", json=webhook_body("p-44", user_id=44)),
    )

    assert await scalar("SELECT count(*) FROM subscriptions") == 3
    for user_id in (42, 43, 44):
        row = await fetch_one(
            "SELECT status, expires_at FROM subscriptions WHERE user_id = :uid", uid=user_id
        )
        assert row.status == "active"
        assert row.expires_at > datetime.now(UTC) + timedelta(days=29)
