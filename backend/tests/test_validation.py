"""Что происходит с телом, которое не удалось разобрать.

Общее правило одно: код ответа 200 и `rejected`. Обращение мы сохранили, значит
повторять его банку незачем, а 4xx он воспринял бы как повод дослать ещё раз.
Здесь перебираются способы прислать мусор — по одному тесту на способ было бы
восемнадцать почти одинаковых функций.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.core.config import get_settings
from tests.conftest import scalar, webhook_body

BROKEN_BODIES = {
    "нет payment_id": {"user_id": 42, "amount": 4900, "status": "CONFIRMED"},
    "нет user_id": {"payment_id": "a", "amount": 4900, "status": "CONFIRMED"},
    "нет amount": {"payment_id": "a", "user_id": 42, "status": "CONFIRMED"},
    "нет status": {"payment_id": "a", "user_id": 42, "amount": 4900},
    "user_id строкой": webhook_body(user_id="сорок два"),
    "user_id ноль": webhook_body(user_id=0),
    "user_id отрицательный": webhook_body(user_id=-1),
    "amount отрицательный": webhook_body(amount=-1),
    "amount дробный": webhook_body(amount=49.5),
    "amount строкой": webhook_body(amount="много"),
    "payment_id пустой": webhook_body(payment_id=""),
    "payment_id длиннее 255": webhook_body(payment_id="x" * 256),
    "status пустой": webhook_body(status=""),
    "status длиннее 64": webhook_body(status="C" * 65),
    "тело — массив": [1, 2, 3],
    "тело — строка": "просто текст",
    "тело — число": 42,
    "тело — null": None,
}


@pytest.mark.parametrize("case", list(BROKEN_BODIES), ids=list(BROKEN_BODIES))
async def test_broken_payload_is_rejected_with_200(client, user, case):
    response = await client.post("/webhook/payment", json=BROKEN_BODIES[case])

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "rejected"
    assert body["errors"], "причина отказа должна быть названа"
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0
    # Даже мусор попадает в журнал: иначе о попытке не останется следа.
    assert await scalar("SELECT count(*) FROM webhook_events") == 1
    assert await scalar("SELECT status FROM webhook_events") == "failed"


async def test_empty_body_is_rejected(client, user):
    response = await client.post(
        "/webhook/payment", content=b"", headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["empty_body"]


async def test_invalid_json_is_rejected(client, user):
    response = await client.post(
        "/webhook/payment", content=b"{not json", headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["invalid_json"]


async def test_error_message_names_the_field(client, user):
    """Отказ должен говорить, что именно не так, а не просто «не приняли»."""
    response = await client.post("/webhook/payment", json=webhook_body(user_id=0))

    errors = response.json()["errors"]
    assert any("user_id" in message for message in errors), errors


@pytest.mark.parametrize("status", ["PENDING", "FAILED", "REFUNDED", "CANCELLED"])
async def test_non_confirmed_status_changes_nothing(client, user, status):
    response = await client.post("/webhook/payment", json=webhook_body(status=status))

    assert response.json()["status"] == "ignored"
    assert response.json()["subscription_expires_at"] is None
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0
    assert await scalar("SELECT status FROM webhook_events") == "ignored"


@pytest.mark.parametrize("status", ["confirmed", "Confirmed", "CONFIRMED ", " confirmed\t"])
async def test_status_is_matched_regardless_of_case_and_spacing(client, user, status):
    """Статус — слово из словаря, а не идентификатор, и регистр в нём ничего не значит.

    Раньше сравнение было точным, и это защищалось тестом: мол, додумывать за банк опаснее.
    Цена такой строгости — сто процентов платежей при опечатке в регистре на той стороне,
    причём молча: код 200, статус «действий не требуется», ни одной ошибки в журнале.
    Об оплате мы узнавали бы от пользователя. Отличать два статуса одним лишь регистром
    не станет ни один банк, поэтому риск обратного размена — нулевой.
    """
    response = await client.post("/webhook/payment", json=webhook_body(status=status))

    assert response.json()["status"] == "processed"
    assert await scalar("SELECT count(*) FROM payments") == 1
    # В базе лежит приведённое значение: иначе один и тот же статус хранится в четырёх
    # написаниях, и любая выборка по нему считает неправду.
    assert await scalar("SELECT status FROM payments") == "CONFIRMED"


async def test_unknown_status_is_ignored_but_never_silently(client, user):
    """«Не знаем такого статуса» обязано быть слышно и банку, и оператору.

    Неизвестное слово попадало в ту же корзину, что и штатный PENDING: 200, ignored,
    пустой data_errors. Разошедшуюся интеграцию в таком журнале не найти.
    """
    response = await client.post("/webhook/payment", json=webhook_body(status="SETTLED_T2"))

    body = response.json()
    assert body["status"] == "ignored"
    assert body["errors"] == ["unknown_status: SETTLED_T2"]
    assert await scalar("SELECT data_errors FROM webhook_events") == ["unknown_status: SETTLED_T2"]


async def test_refund_of_a_paid_payment_is_flagged_for_a_human(client, user):
    """Возврат не обрабатывается, но и не теряется.

    Подписка остаётся оплаченной, а денег за неё уже нет — заметить это можно только
    в журнале, поэтому отметка обязана там появиться.
    """
    await client.post("/webhook/payment", json=webhook_body("refund-me"))
    await client.post("/webhook/payment", json=webhook_body("refund-me", status="REFUNDED"))

    errors = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert errors == ["payment_reversed_by_bank: REFUNDED"]
    # Наружу подробности не уходят: ручка открыта без аутентификации, и по ответу
    # нельзя выяснять, какие платежи у нас есть.
    assert await scalar("SELECT count(*) FROM subscriptions") == 1


async def test_legal_status_sequence_is_not_reported_as_tampering(client, user):
    """AUTHORIZED → CONFIRMED → REFUNDED под одним payment_id — это обычная жизнь платежа.

    Детектор подмены сверял и статус, поэтому срабатывал на каждом законном переходе.
    Сигнал, который звучит в штатном режиме, перестаёт быть сигналом.
    """
    for status in ("AUTHORIZED", "CONFIRMED", "REFUNDED"):
        await client.post("/webhook/payment", json=webhook_body("lifecycle", status=status))

    notes = await scalar("SELECT data_errors FROM webhook_events ORDER BY id ASC OFFSET 1 LIMIT 1")
    assert notes == [], "переход AUTHORIZED → CONFIRMED не должен считаться расхождением"

    # Возврат — не расхождение, но и не пустое место: у него отдельная отметка.
    notes = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert notes == ["payment_reversed_by_bank: REFUNDED"]


@pytest.mark.parametrize(
    "payment_id",
    ["dup-key ", " dup-key", "dup-key\t", "\ndup-key\n"],
    ids=["пробел справа", "пробел слева", "таб", "перевод строки"],
)
async def test_padded_payment_id_is_the_same_payment(client, user, payment_id):
    """Ключ идемпотентности сравнивается побайтово, и пробел по краям делал новый платёж.

    Одна оплата — тридцать дней; шесть написаний одного идентификатора — сто восемьдесят.
    Добавить пробел может и прокси, и рука человека, а пока подпись выключена — кто угодно.
    """
    first = await client.post("/webhook/payment", json=webhook_body("dup-key"))
    second = await client.post("/webhook/payment", json=webhook_body(payment_id))

    assert first.json()["status"] == "processed"
    assert second.json()["status"] == "duplicate"
    assert await scalar("SELECT count(*) FROM payments") == 1


async def test_invisible_character_inside_payment_id_is_refused(client, user):
    """А вот внутри строки чинить нельзя: это изменило бы сам идентификатор.

    «abc-123» с нулевой шириной посередине выглядит как «abc-123» и получил бы
    собственный платёж, поэтому отказ.
    """
    # Символ задан escape-последовательностью намеренно: в исходнике он невидим,
    # и написанный дословно превратил бы этот тест в загадку.
    response = await client.post("/webhook/payment", json=webhook_body("abc\u200b-123"))

    assert response.json()["status"] == "rejected"
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_unknown_fields_do_not_break_processing(client, user):
    """Банк вправе добавить в уведомление свои поля, и это не повод отказывать."""
    body = webhook_body() | {"bank_internal_id": "zzz", "currency": "RUB", "meta": {"a": 1}}

    response = await client.post("/webhook/payment", json=body)

    assert response.json()["status"] == "processed"
    # Лишние поля сохраняются в журнале как есть: разбирать инцидент будут по сырому телу.
    assert await scalar("SELECT raw_payload->>'currency' FROM webhook_events") == "RUB"


async def test_whitespace_only_status_is_refused(client, user):
    """Статуса из одних пробелов не бывает.

    Значение проходило ограничение min_length, после обрезки краёв становилось пустым
    и уходило в журнал отметкой «unknown_status: » — сообщением, по которому нельзя
    понять ровным счётом ничего. Для payment_id такой случай отбивается явно, статус
    оставался без проверки.
    """
    response = await client.post("/webhook/payment", json=webhook_body(status="   \t "))

    assert response.json()["status"] == "rejected"
    assert any("status" in message for message in response.json()["errors"])
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_refund_of_a_payment_we_never_saw_is_not_flagged(client, user):
    """Отметка о возврате ставится только под уже проведённым платежом.

    Иначе она появлялась бы на каждом уведомлении об отмене чужого, не нашего платежа,
    и фильтр «только с ошибками» захлебнулся бы штатным потоком.
    """
    response = await client.post("/webhook/payment", json=webhook_body("never-seen", status="REFUNDED"))

    assert response.json()["status"] == "ignored"
    assert await scalar("SELECT data_errors FROM webhook_events") == []


@pytest.mark.parametrize("field", ["user_id", "amount"])
async def test_boolean_is_not_a_number(client, user, field):
    """true не должно превращаться в единицу.

    В Python bool — подкласс int, и pydantic честно приводил True к 1. Для денег это
    кончалось тем, что уведомление с «user_id: true» тихо зачислялось пользователю №1
    и продлевало подписку ему. Молча переписать присланное нельзя — тот же принцип,
    по которому отбивается изменённый payment_id.
    """
    response = await client.post("/webhook/payment", json=webhook_body(**{field: True}))

    assert response.json()["status"] == "rejected"
    assert any(field in message for message in response.json()["errors"])
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_zero_amount_is_accepted_and_grants_the_period(client, user):
    """Поведение зафиксировано, а не оставлено на догадки.

    Сумма ни с чем не сверяется — цены тарифа в задании нет, — поэтому подтверждённое
    уведомление на ноль даёт полный период. Это осознанный размен, и он описан в README;
    тест существует, чтобы изменение этого решения было видно, а не случилось молча.
    """
    response = await client.post("/webhook/payment", json=webhook_body(amount=0))

    assert response.json()["status"] == "processed"
    assert await scalar("SELECT amount FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions WHERE expires_at > now()") == 1


async def test_period_comes_from_settings(client, user, monkeypatch):
    """Срок подписки берётся из настройки, а не зашит числом 30.

    Все остальные тесты завязаны на значение по умолчанию, поэтому подмена настройки
    на константу не уронила бы ни одного из них.
    """
    monkeypatch.setattr(get_settings(), "subscription_period_days", 7)

    await client.post("/webhook/payment", json=webhook_body())

    days = await scalar("SELECT round(extract(epoch from (expires_at - now())) / 86400) FROM subscriptions")
    assert int(days) == 7


@pytest.mark.parametrize(
    ("field", "value"),
    [("payment_id", ""), ("status", "")],
)
async def test_empty_string_named_plainly(client: AsyncClient, field: str, value: str) -> None:
    """Пустое обязательное поле объясняется словами, а не «короче 1 символов».

    Предел в один символ существует ровно затем, чтобы отбить пустую строку, поэтому
    отказ должен называть эту причину, а не пересказывать устройство схемы.
    """
    body = {"payment_id": "empty-1", "user_id": 42, "amount": 100, "status": "CONFIRMED"}
    body[field] = value

    response = await client.post("/webhook/payment", json=body)

    assert response.status_code == 200
    errors = response.json()["errors"]
    assert errors == [f"{field}: значение пустое"], errors
