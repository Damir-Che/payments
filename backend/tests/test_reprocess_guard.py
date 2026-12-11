"""Запрет переобрабатывать тело, которое пришлось починить при записи.

Postgres не хранит нулевой байт и одиночный суррогат, поэтому в журнал тело кладётся
очищенным: сохранить испорченное уведомление важнее, чем сохранить его дословно. Но
очищенная копия — уже не то, что прислал банк, и разбор её из админки провёл бы платёж
под идентификатором, которого у банка нет: настоящее уведомление получило бы в ответ
«уже обрабатывали» при списанных деньгах и закрытом доступе.

Запрет был, но опирался на поиск подстроки в тексте ошибки валидации и промахивался
на теле, которое отбивалось раньше — по длине. Здесь проверяется и сам запрет,
и то, что он больше не зависит от порядка проверок в pydantic.
"""

from __future__ import annotations

from tests.conftest import scalar, webhook_body

# Ровно на символ длиннее предела схемы, и один из символов — нулевой байт. После очистки
# в журнале остаётся строка ровно в предел, то есть заново разбираемая: это и был обход.
KEY_TOO_LONG_AND_UNSTORABLE = "b" * 255 + "\x00"


async def test_cleaned_body_is_marked_at_write_time(client, user):
    """Факт правки записывается в момент приёма, а не выводится потом из чужой формулировки."""
    await client.post("/webhook/payment", json=webhook_body("nul-here\x00"))

    assert await scalar("SELECT payload_cleaned FROM webhook_events") is True


async def test_untouched_body_is_not_marked(client, user):
    """Обратная сторона: без неё мутация «всегда true» запрещала бы переобработку всему.

    Тогда кнопка в админке не работала бы ни для одного события, а тест на починенное
    тело всё равно оставался бы зелёным.
    """
    await client.post("/webhook/payment", json=webhook_body())

    assert await scalar("SELECT payload_cleaned FROM webhook_events") is False


async def test_cleaned_body_rejected_by_length_still_cannot_be_reprocessed(client, user, auth_headers):
    """Главная регрессия: обход запрета через ограничение длины.

    Ограничение длины в pydantic срабатывает раньше валидаторов, поэтому идентификатор,
    одновременно слишком длинный и с нулевым байтом, попадал в журнал с одной лишь ошибкой
    про длину. Признака починки в ней нет, запрет не срабатывал, и кнопка «Переобработать»
    проводила платёж под ключом из 255 символов, которого банк не присылал.
    """
    rejected = await client.post("/webhook/payment", json=webhook_body(KEY_TOO_LONG_AND_UNSTORABLE))
    event_id = rejected.json()["event_id"]

    assert rejected.json()["status"] == "rejected"
    # Признак записан, хотя в тексте ошибки о нём ни слова: он берётся из сравнения
    # присланного тела с сохранённым, а не из формулировки pydantic.
    assert await scalar("SELECT payload_cleaned FROM webhook_events WHERE id = :id", id=event_id) is True

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.status_code == 409
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0


async def test_refusal_names_the_real_cause_not_the_length(client, user):
    """Причина отказа обязана быть настоящей: по ней оператор решает, что делать дальше.

    Проверка на нехранимый текст стоит до ограничений длины именно поэтому. Пока она была
    после, отказ сообщал про длину — и уведомление выглядело как обычный переросток,
    хотя дело было в символе, которого база не принимает.
    """
    response = await client.post("/webhook/payment", json=webhook_body(KEY_TOO_LONG_AND_UNSTORABLE))

    errors = response.json()["errors"]
    assert any("нельзя сохранить" in message for message in errors), errors
    assert not any("255" in message for message in errors), errors


async def test_body_we_could_not_store_faithfully_is_marked(client, user):
    """Признак ставится и там, где подмену делает не очистка строк, а сам разбор.

    Тело `null`, пустое тело, слишком большое, слишком глубокое, нечитаемые байты —
    во всех этих случаях в журнал ложится заглушка или пустой объект, то есть не то,
    что прислал банк. Сравнение двух копий такую подмену не видит: она случается раньше.
    """
    cases = {
        "null": b"null",
        "пустое тело": b"",
        "битый JSON": b"{not json",
        "слишком глубокое": b"[" * 200 + b"]" * 200,
    }
    for case, raw in cases.items():
        response = await client.post(
            "/webhook/payment", content=raw, headers={"content-type": "application/json"}
        )
        assert response.json()["status"] == "rejected", case
        event_id = response.json()["event_id"]
        marked = await scalar("SELECT payload_cleaned FROM webhook_events WHERE id = :id", id=event_id)
        assert marked is True, f"{case}: сохранённая копия отличается от присланной, а признака нет"


async def test_such_an_event_cannot_be_reprocessed(client, user, auth_headers):
    """И, как следствие, разобрать сохранённую копию заново нельзя: она не от банка."""
    rejected = await client.post(
        "/webhook/payment", content=b"null", headers={"content-type": "application/json"}
    )
    event_id = rejected.json()["event_id"]

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.status_code == 409
