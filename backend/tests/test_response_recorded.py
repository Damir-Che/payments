"""Журнал хранит не только присланное, но и то, чем мы на это ответили.

Разбор спорного случая всегда двусторонний, а вторая половина восстанавливалась в уме
и восстанавливалась неточно: статус ответа и статус записи — намеренно разные словари,
а дату окончания подписки из журнала не вывести вовсе.

Здесь проверяется главное свойство: в журнале лежит ровно то тело, которое получил
отправитель. Сверка идёт с настоящим ответом ручки, а не с ожиданием, выписанным руками, —
иначе тест закрепил бы вторую версию формата вместо того, чтобы ловить расхождение.
"""

from __future__ import annotations

import json

from app.core.db import session_scope, transaction
from app.repositories import WebhookEventRepository
from tests.conftest import create_user, execute, scalar, webhook_body


async def stored_response(payment_id: str):
    """Ответ, записанный в журнал для последнего события с этим ключом."""
    raw = await scalar(
        "select response_body from webhook_events where event_key = :key order by id desc limit 1",
        key=payment_id,
    )
    return json.loads(raw) if isinstance(raw, str) else raw


async def test_processed_response_matches_what_sender_got(client, user):
    """Проведённый платёж: в журнале то же тело, что ушло банку."""
    response = await client.post("/webhook/payment", json=webhook_body("resp-1"))

    assert response.status_code == 200
    assert await stored_response("resp-1") == response.json()


async def test_duplicate_response_matches(client, user):
    """Повтор отвечает иначе, чем первое уведомление, и это тоже попадает в журнал."""
    await client.post("/webhook/payment", json=webhook_body("resp-2"))
    repeat = await client.post("/webhook/payment", json=webhook_body("resp-2"))

    stored = await stored_response("resp-2")
    assert stored == repeat.json()
    assert stored["status"] == "duplicate"


async def test_ignored_response_matches(client, user):
    """Статус не CONFIRMED — действий не требуется, но ответ всё равно записан."""
    response = await client.post("/webhook/payment", json=webhook_body("resp-3", status="PENDING"))

    stored = await stored_response("resp-3")
    assert stored == response.json()
    assert stored["status"] == "ignored"


async def test_rejected_response_recorded(client):
    """Отказ разбора: в журнале лежит rejected, хотя сама запись помечена failed.

    Ровно то расхождение, ради которого ответ и понадобилось хранить: вывести одно
    из другого нельзя, словари разные.
    """
    response = await client.post("/webhook/payment", json=webhook_body("resp-4", amount=-1))

    status_in_journal = await scalar("select status from webhook_events order by id desc limit 1")
    stored = await scalar("select response_body from webhook_events order by id desc limit 1")
    stored = json.loads(stored) if isinstance(stored, str) else stored

    assert stored == response.json()
    assert stored["status"] == "rejected"
    assert status_in_journal == "failed"


async def test_expires_at_is_not_derivable_from_journal(client, user):
    """Дата окончания подписки есть только в сохранённом ответе.

    Проверка держит смысл колонки: если бы ответ восстанавливали из журнала, это поле
    взять было бы неоткуда, и банк с нами спорил бы о числе, которого мы не помним.
    """
    response = await client.post("/webhook/payment", json=webhook_body("resp-5"))

    stored = await stored_response("resp-5")
    assert stored["subscription_expires_at"] == response.json()["subscription_expires_at"]
    assert stored["subscription_expires_at"] is not None


async def test_no_response_until_parsed(client, user):
    """Пока разбор не дошёл до ответа, поле остаётся пустым, а не пустым объектом.

    Различить эти состояния обязательно: событие, записанное перед падением, выглядит
    именно так, и разбирают его руками.
    """
    await client.post("/webhook/payment", json=webhook_body("resp-6"))
    await execute(
        "update webhook_events set response_body = null, status = 'received' where event_key = 'resp-6'"
    )

    assert await stored_response("resp-6") is None


async def test_created_event_has_no_response_yet():
    """Строка события заводится до разбора — ответа в ней ещё нет, и это NULL.

    Пустой объект здесь означал бы «ответили пустотой», то есть утверждение о событии,
    которого не было. Проверка идёт на уровне репозитория, потому что через ручку это
    состояние живёт доли секунды: сразу за созданием идёт отметка об исходе.
    """
    async with session_scope() as session, transaction(session):
        event = await WebhookEventRepository(session).create(
            raw_payload={"payment_id": "resp-7"},
            headers={},
            request_ip=None,
            signature_valid=None,
        )
        event_id = event.id

    stored = await scalar("select response_body from webhook_events where id = :id", id=event_id)
    assert stored is None


async def test_reprocess_updates_response_when_event_had_failed(client, auth_headers):
    """Успешная переобработка переписывает ответ: прежний отказ больше не действителен."""
    failed = await client.post("/webhook/payment", json=webhook_body("resp-9", user_id=778))
    event_id = failed.json()["event_id"]
    assert await stored_response("resp-9") == failed.json()

    await create_user(778)
    again = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert again.json()["status"] == "processed"
    assert await stored_response("resp-9") == again.json()


async def test_reprocess_of_processed_event_keeps_first_answer(client, user, auth_headers):
    """История проведённого события не переписывается — в том числе ответ.

    Нажатие «Переобработать» на уже проведённом платеже упирается в уникальный индекс
    и отвечает duplicate, но строка журнала остаётся такой, какой была: статус processed
    и ответ, которым платёж был проведён. Переписать здесь один лишь ответ значило бы
    оставить в одной строке processed рядом с ответом duplicate — то есть сделать запись
    противоречащей самой себе.
    """
    first = await client.post("/webhook/payment", json=webhook_body("resp-10"))
    event_id = first.json()["event_id"]

    again = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert again.json()["status"] == "duplicate"
    stored = await stored_response("resp-10")
    assert stored == first.json()
    assert stored["status"] == "processed"
