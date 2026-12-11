"""Ключ идемпотентности: одна оплата — один платёж, как бы её ни записали.

Сравнение в базе идёт побайтово, поэтому любые два написания одного и того же
идентификатора — это два платежа и два продления подписки за одну оплату. Края строки
и регистр статуса разобраны в test_validation.py; здесь то, что глазами не различается
вовсе, и обратная сторона — что чинить идентификатор за банк нельзя.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime, timedelta

import pytest

from tests.conftest import scalar, webhook_body

# «café-1» в двух нормальных формах: NFC — готовая буква é одним символом, NFD — обычная e
# плюс отдельный знак ударения. На экране неразличимы, в базе это разные байты.
COMPOSED = unicodedata.normalize("NFC", "café-1")
DECOMPOSED = unicodedata.normalize("NFD", "café-1")


def test_the_two_forms_really_differ():
    """Иначе тесты ниже проверяли бы, что одна и та же строка равна сама себе."""
    assert COMPOSED != DECOMPOSED
    assert COMPOSED.encode() != DECOMPOSED.encode()


async def test_unicode_forms_of_one_key_are_one_payment(client, user):
    """Регрессия: две формы записи давали два платежа и шестьдесят дней за одну оплату.

    Отбор невидимых символов эту подмену не ловит: комбинирующий знак ударения относится
    к категории Mn и невидимым не считается — он и правда виден, просто не отдельно.
    """
    first = await client.post("/webhook/payment", json=webhook_body(COMPOSED))
    second = await client.post("/webhook/payment", json=webhook_body(DECOMPOSED))

    assert first.json()["status"] == "processed"
    assert second.json()["status"] == "duplicate"
    assert await scalar("SELECT count(*) FROM payments") == 1


async def test_unicode_forms_of_one_key_extend_subscription_once(client, user):
    """Главное следствие: доступ выдаётся за одну оплату один раз."""
    await client.post("/webhook/payment", json=webhook_body(COMPOSED))
    await client.post("/webhook/payment", json=webhook_body(DECOMPOSED))

    expires_at = await scalar("SELECT expires_at FROM subscriptions WHERE user_id = 42")
    expected = datetime.now(UTC) + timedelta(days=30)

    assert abs((expires_at - expected).total_seconds()) < 60, "подписка продлена дважды"


async def test_journal_key_of_a_rejected_event_is_normalized(client, user):
    """Ключ поиска нормализуется и там, где до доменного слоя дело не дошло.

    У проведённого платежа ключ журнала всё равно перезаписывается разобранным значением,
    поэтому проверять надо отказ: тело не прошло валидацию, и в журнале остаётся ровно
    то, что записал приёмник. Без нормализации такое событие не найти поиском по тому
    идентификатору, который показывает банк, — на экране строки одинаковые, в базе разные.

    Отказ здесь по user_id: сам идентификатор платежа при этом безупречен.
    """
    response = await client.post("/webhook/payment", json=webhook_body(DECOMPOSED, user_id=0))
    assert response.json()["status"] == "rejected"

    assert await scalar("SELECT event_key FROM webhook_events") == COMPOSED


async def test_journal_key_matches_the_payment_it_created(client, user):
    """А у проведённого платежа ключ журнала и ключ платежа обязаны совпадать."""
    await client.post("/webhook/payment", json=webhook_body(DECOMPOSED))

    stored_key = await scalar("SELECT event_key FROM webhook_events ORDER BY id DESC LIMIT 1")
    stored_payment = await scalar("SELECT payment_id FROM payments")

    assert stored_key == stored_payment == COMPOSED


async def test_ordinary_space_inside_the_key_is_accepted(client, user):
    """Обычный пробел внутри — не подмена, и отказывать в нём значит терять платёж.

    Он виден, ни за что себя не выдаёт, и такое уведомление не станет валидным никогда:
    банк повторит его в том же виде, а мы будем отвечать отказом до последнего повтора.
    """
    response = await client.post("/webhook/payment", json=webhook_body("inv 123"))

    assert response.json()["status"] == "processed"
    assert await scalar("SELECT payment_id FROM payments") == "inv 123"


@pytest.mark.parametrize(
    ("payment_id", "case"),
    [
        ("abc​-123", "нулевая ширина"),
        ("abc 123", "неразрывный пробел"),
        ("abc 123", "пробел цифровой ширины"),
    ],
    ids=["нулевая ширина", "неразрывный пробел", "пробел цифровой ширины"],
)
async def test_masquerading_characters_are_still_refused(client, user, payment_id, case):
    """Обратная сторона послабления: маскирующиеся под пробел символы по-прежнему отбиваются.

    Без этой проверки достаточно было бы разрешить всю категорию Zs целиком, и «abc 123»
    с неразрывным пробелом получил бы собственный платёж, выглядя как обычная строка.
    """
    response = await client.post("/webhook/payment", json=webhook_body(payment_id))

    assert response.json()["status"] == "rejected"
    assert await scalar("SELECT count(*) FROM payments") == 0
