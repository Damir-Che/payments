"""Проверка подписи входящего уведомления.

По умолчанию проверка выключена, чтобы эндпоинт можно было дёрнуть сразу после запуска.
Здесь она включается принудительно и проверяется в обе стороны: валидная подпись проходит,
любая невалидная останавливает запрос до бизнес-логики.
"""

from __future__ import annotations

import json
import time

import pytest

from app.core.config import get_settings
from app.core.security import build_signature_header
from tests.conftest import create_user, scalar, webhook_body

SECRET = "test-secret"


@pytest.fixture
def signature_required(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_signature_enabled", True)
    monkeypatch.setattr(settings, "webhook_signature_secret", SECRET)
    return settings


def signed_request(body: dict, *, secret: str = SECRET, timestamp: int | None = None):
    """Тело подписывается ровно в том виде, в каком уйдёт в сеть."""
    raw = json.dumps(body).encode()
    return raw, build_signature_header(raw, secret, timestamp)


async def test_valid_signature_passes(client, user, signature_required):
    raw, header = signed_request(webhook_body())

    response = await client.post(
        "/webhook/payment",
        content=raw,
        headers={"content-type": "application/json", "X-Signature": header},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    assert await scalar("SELECT signature_valid FROM webhook_events ORDER BY id DESC LIMIT 1") is True


async def test_missing_signature_is_rejected(client, user, signature_required):
    response = await client.post("/webhook/payment", json=webhook_body())

    assert response.status_code == 401
    assert response.json()["errors"] == ["signature_header_missing"]
    # До бизнес-логики запрос не дошёл, но в журнале остался: попытки подделать
    # уведомление — ценные данные для разбора.
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT status FROM webhook_events ORDER BY id DESC LIMIT 1") == "unauthorized"


async def test_wrong_secret_is_rejected(client, user, signature_required):
    raw, header = signed_request(webhook_body(), secret="wrong-secret")

    response = await client.post(
        "/webhook/payment",
        content=raw,
        headers={"content-type": "application/json", "X-Signature": header},
    )

    assert response.status_code == 401
    assert response.json()["errors"] == ["signature_mismatch"]


async def test_tampered_body_is_rejected(client, user, signature_required):
    """Подпись считается от тела, поэтому подмена суммы после подписания не проходит."""
    raw, header = signed_request(webhook_body())
    tampered = raw.replace(b'"amount": 4900', b'"amount": 1')

    response = await client.post(
        "/webhook/payment",
        content=tampered,
        headers={"content-type": "application/json", "X-Signature": header},
    )

    assert response.status_code == 401
    assert response.json()["errors"] == ["signature_mismatch"]


async def test_stale_signature_is_rejected(client, user, signature_required):
    """Метка времени внутри подписи не даёт переиграть когда-то перехваченный запрос."""
    old_timestamp = int(time.time()) - 3600
    raw, header = signed_request(webhook_body(), timestamp=old_timestamp)

    response = await client.post(
        "/webhook/payment",
        content=raw,
        headers={"content-type": "application/json", "X-Signature": header},
    )

    assert response.status_code == 401
    assert response.json()["errors"] == ["signature_timestamp_out_of_tolerance"]


async def test_non_ascii_signature_is_rejected_not_crashed(client, user, signature_required):
    """Заголовок приходит извне, и в нём может оказаться что угодно.

    Регрессия: сравнение подписей шло по строкам, а ``hmac.compare_digest`` для str
    работает только с ASCII. Один произвольный байт в заголовке — и вместо честного
    401 эндпоинт отдавал 500, то есть подсказывал банку повторить запрос.

    Заголовок задаётся байтами: HTTP декодирует их как latin-1, и 0xFF превращается
    в символ, который ASCII уже не является. Это ровно то, что придёт по проводу.
    """
    # Метка времени свежая: иначе запрос отобьётся на проверке окна, не дойдя до сравнения.
    header = f"t={int(time.time())},s=".encode() + b"\xff"

    response = await client.post(
        "/webhook/payment",
        json=webhook_body(),
        headers={b"X-Signature": header},
    )

    assert response.status_code == 401
    assert response.json()["errors"] == ["signature_mismatch"]


async def test_unsigned_event_cannot_be_replayed_from_admin(client, user, signature_required):
    """Граница безопасности проходит и через кнопку «Переобработать».

    Поддельное уведомление получает 401, но тело остаётся лежать в журнале, и разбор
    из админки принял бы его за настоящее: подпись проверена на входе и обойдена на один
    клик позже. В списке подделка отличается от честного уведомления одной колонкой.
    """
    forged = webhook_body(payment_id="forged", amount=999_999)

    refused = await client.post("/webhook/payment", json=forged)
    assert refused.status_code == 401
    event_id = await scalar("SELECT id FROM webhook_events ORDER BY id DESC LIMIT 1")

    headers = {"Authorization": f"Bearer {get_settings().admin_token}"}
    replay = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=headers)

    assert replay.status_code == 409
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0


async def test_signed_event_can_still_be_reprocessed(client, user, signature_required):
    """Запрет не должен ломать сам смысл ручки: подтверждённое уведомление разбирается."""
    raw, header = signed_request(webhook_body(payment_id="honest", user_id=777))
    rejected = await client.post(
        "/webhook/payment",
        content=raw,
        headers={"content-type": "application/json", "X-Signature": header},
    )
    assert rejected.json()["status"] == "rejected"
    event_id = rejected.json()["event_id"]

    await create_user(777)
    headers = {"Authorization": f"Bearer {get_settings().admin_token}"}
    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=headers)

    assert response.status_code == 200
    assert response.json()["status"] == "processed"


async def test_unchecked_signature_is_not_recorded_as_valid(client, user):
    """«Не проверяли» и «проверили, сошлось» — разные вещи, и в журнале тоже.

    Раньше при выключенной проверке в колонку писалось true. Журнал утверждал факт,
    которого не было, а в админке горел зелёный тег.
    """
    await client.post("/webhook/payment", json=webhook_body())

    assert await scalar("SELECT signature_valid FROM webhook_events") is None


async def test_unchecked_event_cannot_be_replayed_once_signature_is_required(client, user, monkeypatch):
    """Включение проверки должно закрывать и то, что накопилось до него.

    Пока проверка была выключена, все события помечались как подписанные, и заслон
    на переобработке пропускал весь этот объём: защита закрывала будущее и оставляла
    открытым прошлое.
    """
    unchecked = await client.post("/webhook/payment", json=webhook_body("old", user_id=777))
    event_id = unchecked.json()["event_id"]

    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_signature_enabled", True)
    monkeypatch.setattr(settings, "webhook_signature_secret", SECRET)

    headers = {"Authorization": f"Bearer {settings.admin_token}"}
    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=headers)

    assert response.status_code == 409
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_unchecked_event_is_reprocessable_while_signature_stays_off(client, user, auth_headers):
    """Пока политика не менялась, переобработка работает: иначе кнопка бесполезна."""
    failed = await client.post("/webhook/payment", json=webhook_body("late", user_id=777))
    event_id = failed.json()["event_id"]
    await create_user(777)

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["status"] == "processed"


async def test_signature_disabled_by_default(client, user):
    response = await client.post("/webhook/payment", json=webhook_body())

    assert response.status_code == 200
    assert response.json()["status"] == "processed"


async def test_unauthorized_response_is_recorded(client, user, signature_required):
    """Единственный ответ не с кодом 200 записывается тоже — о нём и будут спорить."""
    response = await client.post(
        "/webhook/payment",
        content=json.dumps(webhook_body("unauth-1")).encode(),
        headers={"content-type": "application/json", "X-Signature": "sha256=deadbeef"},
    )

    assert response.status_code == 401
    stored = await scalar("select response_body from webhook_events order by id desc limit 1")
    stored = json.loads(stored) if isinstance(stored, str) else stored
    assert stored == response.json()
    assert stored["status"] == "unauthorized"
