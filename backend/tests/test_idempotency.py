"""Требование 2 задания: повторные уведомления от банка.

Здесь проверяется последовательный повтор. Одновременный разобран в test_concurrency.py —
это принципиально разные ситуации, и защищают от них разные механизмы.
"""

from __future__ import annotations

from tests.conftest import scalar, webhook_body


async def test_three_identical_webhooks_create_single_payment(client, user):
    responses = [await client.post("/webhook/payment", json=webhook_body()) for _ in range(3)]

    assert [r.json()["status"] for r in responses] == ["processed", "duplicate", "duplicate"]
    assert await scalar("SELECT count(*) FROM payments") == 1


async def test_repeat_does_not_extend_subscription(client, user):
    first = await client.post("/webhook/payment", json=webhook_body())
    expiry_after_first = first.json()["subscription_expires_at"]

    for _ in range(3):
        repeat = await client.post("/webhook/payment", json=webhook_body())
        # Ответ на повтор совпадает с первым до символа: по трём вызовам подряд сразу видно,
        # что подписка не сдвинулась.
        assert repeat.json()["subscription_expires_at"] == expiry_after_first

    assert await scalar("SELECT count(*) FROM subscriptions") == 1


async def test_duplicate_is_visible_in_journal(client, user):
    await client.post("/webhook/payment", json=webhook_body())
    await client.post("/webhook/payment", json=webhook_body())

    # Обработан один раз, но получены оба уведомления: журнал хранит факт каждого обращения.
    assert await scalar("SELECT count(*) FROM webhook_events WHERE status = 'processed'") == 1
    assert await scalar("SELECT count(*) FROM webhook_events WHERE status = 'duplicate'") == 1


async def test_different_payment_ids_are_not_duplicates(client, user):
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await client.post("/webhook/payment", json=webhook_body("p-2"))

    assert await scalar("SELECT count(*) FROM payments") == 2
