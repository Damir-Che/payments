"""Базовое поведение эндпоинта: требование 1 задания и разбор нештатных уведомлений."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.core.limits import MAX_EXPIRES_AT
from tests.conftest import execute, fetch_one, scalar, webhook_body


async def test_confirmed_payment_creates_payment_and_activates_subscription(client, user):
    response = await client.post("/webhook/payment", json=webhook_body())

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "processed"
    assert body["payment_id"] == "abc-123"

    payment = await fetch_one(
        "SELECT payment_id, user_id, amount, status FROM payments WHERE payment_id = :pid",
        pid="abc-123",
    )
    assert payment == ("abc-123", 42, 4900, "CONFIRMED")

    subscription = await fetch_one(
        "SELECT status, expires_at FROM subscriptions WHERE user_id = :uid", uid=42
    )
    assert subscription.status == "active"

    expected = datetime.now(UTC) + timedelta(days=30)
    assert abs((subscription.expires_at - expected).total_seconds()) < 60


async def test_second_payment_extends_from_existing_expiry(client, user):
    """Договорённость с заказчиком: оплаченные дни не сгорают, период прибавляется к сроку."""
    first = await client.post("/webhook/payment", json=webhook_body("p-1"))
    second = await client.post("/webhook/payment", json=webhook_body("p-2"))

    first_expiry = datetime.fromisoformat(first.json()["subscription_expires_at"])
    second_expiry = datetime.fromisoformat(second.json()["subscription_expires_at"])

    assert second.json()["status"] == "processed"
    assert abs((second_expiry - first_expiry) - timedelta(days=30)).total_seconds() < 2


async def test_expired_subscription_restarts_from_now(client, user):
    """Вторая половина той же договорённости, и она важнее первой.

    Если подписка давно истекла, тридцать дней отсчитываются от текущего момента,
    а не прибавляются к протухшей дате. Иначе человек заплатил, а доступ ему открыли
    задним числом: `GREATEST(expires_at, now())` существует ровно ради этого случая.
    """
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await execute("UPDATE subscriptions SET expires_at = now() - interval '100 days'")

    response = await client.post("/webhook/payment", json=webhook_body("p-2"))

    expiry = datetime.fromisoformat(response.json()["subscription_expires_at"])
    expected = datetime.now(UTC) + timedelta(days=30)
    assert response.json()["status"] == "processed"
    assert abs((expiry - expected).total_seconds()) < 60


async def test_revoked_subscription_does_not_come_back_with_its_days(client, user):
    """Отзыв доступа не отменяется следующим платежом.

    Единственный способ отозвать подписку, который даёт схема, — статус 'expired'.
    Арифметика продления смотрела только на дату, поэтому погашенная подписка со сроком
    на год вперёд возвращалась целиком: человек доплачивал тридцать дней и получал год
    и месяц. Возврат, чарджбэк, бан — сценарий бытовой.
    """
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await execute("UPDATE subscriptions SET status = 'expired', expires_at = now() + interval '300 days'")

    response = await client.post("/webhook/payment", json=webhook_body("p-2"))

    expiry = datetime.fromisoformat(response.json()["subscription_expires_at"])
    expected = datetime.now(UTC) + timedelta(days=30)
    assert response.json()["status"] == "processed"
    assert abs((expiry - expected).total_seconds()) < 60
    assert await scalar("SELECT status FROM subscriptions") == "active"


async def test_subscription_date_can_never_grow_beyond_what_we_can_read_back(client, user):
    """У накопления должен быть потолок, иначе оно ломает чтение.

    Postgres хранит даты до 294277 года, а datetime в Python заканчивается на 9999-м.
    Дата между этими пределами записывалась молча и падала при чтении: список подписок
    в админке отсортирован по убыванию даты, поэтому одна такая строка вставала первой
    и роняла весь раздел, а вебхук отвечал банку 500 — то есть «повтори» — навсегда.
    """
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    # Двадцатое декабря 9999-го: тридцать дней сверху уже не помещаются в datetime.
    # Дата выбрана так, что без потолка запрос уходит за предел, а не остаётся под ним —
    # иначе тест проходит одинаково с защитой и без неё.
    await execute("UPDATE subscriptions SET expires_at = timestamptz '9999-12-20 00:00:00+00'")

    response = await client.post("/webhook/payment", json=webhook_body("p-2"))

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    assert datetime.fromisoformat(response.json()["subscription_expires_at"]) == MAX_EXPIRES_AT
    # И главное — строку по-прежнему можно прочитать обратно через админку.
    assert await scalar("SELECT count(*) FROM subscriptions WHERE expires_at > now()") == 1


async def test_secrets_from_headers_do_not_reach_the_journal(client, user):
    """Заголовки сохраняются целиком, но чужие секреты в базе нам не нужны."""
    await client.post(
        "/webhook/payment",
        json=webhook_body(),
        headers={"Authorization": "Bearer super-secret-token", "X-Real-Ip": "10.0.0.1"},
    )

    headers = await scalar("SELECT headers FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert headers["authorization"] == "***"
    # Маскируется только чувствительное: остальное нужно при разборе инцидента.
    assert headers["x-real-ip"] == "10.0.0.1"


async def test_request_id_is_echoed_back(client, user):
    """По одному значению поднимается вся история обработки конкретного уведомления."""
    response = await client.post(
        "/webhook/payment", json=webhook_body(), headers={"X-Request-Id": "trace-42"}
    )

    assert response.headers["X-Request-Id"] == "trace-42"


async def test_non_confirmed_status_is_ignored(client, user):
    response = await client.post("/webhook/payment", json=webhook_body(status="PENDING"))

    assert response.status_code == 200
    assert response.json()["status"] == "ignored"
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0
    assert await scalar("SELECT status FROM webhook_events ORDER BY id DESC LIMIT 1") == "ignored"


async def test_unknown_user_is_recorded_but_rejected(client, user):
    """Принятое решение: банку 200, событие остаётся в журнале с пометкой.

    Ошибку банку не отдаём: он не отвечает за состояние нашей базы, ретрай ничего не изменит,
    а терять факт оплаты нельзя.
    """
    response = await client.post("/webhook/payment", json=webhook_body(user_id=999))

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["errors"] == ["user_not_found"]
    assert await scalar("SELECT count(*) FROM payments") == 0

    event = await fetch_one("SELECT status, data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert event.status == "failed"
    assert event.data_errors == ["user_not_found"]


async def test_broken_json_is_saved_as_is(client, user):
    response = await client.post(
        "/webhook/payment", content=b"{not a json", headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["invalid_json"]
    assert await scalar("SELECT count(*) FROM webhook_events WHERE status = 'failed'") == 1
    # Имя теста обещает «сохранено как есть», и это надо проверять, а не подразумевать:
    # тело ложится строкой, потому что разобрать его не вышло, но ложится целиком.
    assert await scalar("SELECT raw_payload FROM webhook_events") == "{not a json"


async def test_missing_fields_are_reported_per_field(client, user):
    response = await client.post("/webhook/payment", json={"payment_id": "only-id"})

    assert response.status_code == 200
    errors = response.json()["errors"]
    assert any("user_id" in error for error in errors)
    assert any("amount" in error for error in errors)
    assert any("status" in error for error in errors)


async def test_every_request_is_journalled(client, user):
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await client.post("/webhook/payment", json=webhook_body("p-1"))
    await client.post("/webhook/payment", json=webhook_body(status="CANCELLED"))

    # Три обращения — три записи в журнале, независимо от исхода каждого.
    assert await scalar("SELECT count(*) FROM webhook_events") == 3
    assert await scalar("SELECT count(*) FROM webhook_events WHERE raw_payload IS NOT NULL") == 3
