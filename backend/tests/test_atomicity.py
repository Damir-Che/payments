"""Требование 3 задания: падение между «записали платёж» и «дали подписку».

Сбой моделируется двумя способами, и они проверяют разное.

Большинство тестов подменяют метод продления подписки, чтобы он упал ровно в нужный момент.
Это удобно и быстро, но доказывает лишь то, что SQLAlchemy откатывает транзакцию на
исключении. Настоящий вопрос задания другой: что будет, если процесс не бросит исключение,
а просто исчезнет.

Поэтому есть отдельный тест, который убивает соединение с базой изнутри Postgres через
pg_terminate_backend — то есть воспроизводит именно обрыв, а не аккуратный откат.
Без него набор доказывал бы не то, что обещает.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.repositories.payment_repository import PaymentRepository
from app.repositories.subscription_repository import SubscriptionRepository
from tests.conftest import fetch_one, scalar, webhook_body


class InjectedCrashError(RuntimeError):
    """Имитация падения процесса между двумя записями."""


@pytest.fixture
def crash_after_payment_insert(monkeypatch):
    async def boom(self, **kwargs):
        raise InjectedCrashError("сервер упал между записью платежа и активацией подписки")

    monkeypatch.setattr(SubscriptionRepository, "activate_or_extend", boom)


async def _returns_none(*args, **kwargs):
    """Заглушка репозитория: «строки нет» на любой вопрос."""
    return None


async def test_crash_between_steps_leaves_no_payment(client, user, crash_after_payment_insert):
    response = await client.post("/webhook/payment", json=webhook_body())

    # Единственный случай, когда банку имеет смысл повторить уведомление.
    assert response.status_code == 500

    assert await scalar("SELECT count(*) FROM payments") == 0, "платёж не должен остаться без подписки"
    assert await scalar("SELECT count(*) FROM subscriptions") == 0


async def test_crash_leaves_event_in_journal_for_retry(client, user, crash_after_payment_insert):
    """Журнал живёт в отдельной транзакции, поэтому переживает откат бизнес-транзакции.

    Именно ради этого запись о полученном уведомлении коммитится до обработки: факт
    обращения банка сохраняется, даже когда сама обработка не удалась.
    """
    await client.post("/webhook/payment", json=webhook_body())

    event = await fetch_one("SELECT status, raw_payload FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert event is not None
    assert event.status == "received"
    assert event.raw_payload["payment_id"] == "abc-123"


async def test_retry_after_crash_completes_normally(client, user, monkeypatch):
    """Банк повторяет уведомление, сбой уже устранён — состояние становится консистентным."""
    original = SubscriptionRepository.activate_or_extend
    calls = {"count": 0}

    async def fail_once(self, **kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise InjectedCrashError("падение на первой попытке")
        return await original(self, **kwargs)

    monkeypatch.setattr(SubscriptionRepository, "activate_or_extend", fail_once)

    first = await client.post("/webhook/payment", json=webhook_body())
    assert first.status_code == 500
    assert await scalar("SELECT count(*) FROM payments") == 0

    second = await client.post("/webhook/payment", json=webhook_body())
    assert second.status_code == 200
    assert second.json()["status"] == "processed"

    # Ровно один платёж и ровно одно продление: первая попытка не оставила следов.
    assert await scalar("SELECT count(*) FROM payments") == 1
    expires_at = await scalar("SELECT expires_at FROM subscriptions WHERE user_id = 42")
    expected = datetime.now(UTC) + timedelta(days=30)
    assert abs((expires_at - expected).total_seconds()) < 60


async def test_killed_connection_leaves_nothing_behind(client, user):
    """Настоящий обрыв, а не аккуратное исключение.

    Соединение убивается изнутри Postgres в тот момент, когда платёж уже вставлен,
    а подписка ещё нет. Приложение при этом не получает шанса «красиво откатиться» —
    ровно то, что происходит при падении процесса или обрыве сети.

    Задание требует, чтобы после такого в базе не осталось состояния «деньги есть,
    доступа нет». Остальные тесты этого файла проверяют откат по исключению, а этот —
    сам обрыв.
    """
    original = SubscriptionRepository.activate_or_extend

    async def kill_connection(self, **kwargs):
        # Терминируем текущий бэкенд той же сессии: незакоммиченная вставка платежа
        # уходит вместе с ним.
        await self.session.execute(text("SELECT pg_terminate_backend(pg_backend_pid())"))
        return await original(self, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SubscriptionRepository, "activate_or_extend", kill_connection)
        response = await client.post("/webhook/payment", json=webhook_body())

    # Банку уходит 5xx — единственный код, по которому повтор осмыслен.
    assert response.status_code == 500
    assert await scalar("SELECT count(*) FROM payments") == 0, "платёж не должен пережить обрыв"
    assert await scalar("SELECT count(*) FROM subscriptions") == 0

    # Уведомление осталось в журнале: оно коммитилось отдельной транзакцией до обработки.
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


async def test_error_response_still_carries_cors_and_request_id(client, user, crash_after_payment_insert):
    """Ответ 500 обязан оставаться пригодным для разбора.

    Обработчик сбоя жил снаружи всех middleware, поэтому его ответ уходил без
    CORS-заголовков и без X-Request-Id — ровно в том случае, ради которого и то и другое
    заводилось: браузер режет такой ответ до JS, и админка показывает «Network Error»
    вместо причины, а у банка нет идентификатора, с которым идти в поддержку.
    """
    response = await client.post(
        "/webhook/payment",
        json=webhook_body(),
        headers={"Origin": "http://localhost:5173", "X-Request-Id": "trace-500"},
    )

    assert response.status_code == 500
    assert response.headers["X-Request-Id"] == "trace-500"
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
    # И тело в той же форме, что у всех остальных отказов: его разбирает админка.
    assert response.json() == {"status": "error", "errors": ["internal_error"]}


async def test_payment_and_subscription_are_written_in_one_transaction(client, user):
    """Обратная проверка: в нормальном сценарии обе записи появляются вместе."""
    await client.post("/webhook/payment", json=webhook_body())

    assert await scalar("SELECT count(*) FROM payments") == 1
    assert await scalar("SELECT count(*) FROM subscriptions") == 1

    # Журнал ссылается на созданный платёж, то есть отметка об обработке
    # закоммичена той же транзакцией, что и сам платёж.
    event = await fetch_one("SELECT status, linked_payment_id FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert event.status == "processed"
    assert event.linked_payment_id is not None


async def test_payment_that_vanishes_after_a_conflict_never_extends_a_subscription(client, user, monkeypatch):
    """База сказала «такой платёж уже есть», и тут же — «нет такого платежа».

    Объяснения этому у нас нет, и код когда-то просто проваливался дальше: подписка
    продлевалась на тридцать дней, а платежа, за который это сделано, не существовало.
    Молчаливое продление без платежа — худший из возможных исходов, поэтому здесь отказ.

    Снаружи это состояние недостижимо (спекулятивная вставка Postgres дожидается
    конкурента), поэтому единственный способ его проверить — подменить репозиторий.
    Ветка без теста и с самым громким комментарием в файле — плохое сочетание.
    """
    monkeypatch.setattr(PaymentRepository, "insert_if_absent", _returns_none)
    monkeypatch.setattr(PaymentRepository, "stored", _returns_none)

    response = await client.post("/webhook/payment", json=webhook_body())

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["errors"] == ["payment_vanished_after_conflict"]
    assert await scalar("SELECT count(*) FROM subscriptions") == 0
    assert await scalar("SELECT status FROM webhook_events ORDER BY id DESC LIMIT 1") == "failed"


async def test_permanent_database_refusal_is_not_a_reason_to_retry(client, user, monkeypatch):
    """База отказала из-за самого значения — банку отвечаем 200, а не 5xx.

    Классификация отказа определяет, повторит банк уведомление или нет, и ошибиться
    дорого в обе стороны: на «постоянном» банк уходит в бесконечный ретрай, на «временном»
    мы теряем платёж, сказав «всё в порядке». Ветку не покрывал ни один тест — при том
    что её цена расписана в докстринге целым абзацем.
    """

    async def refuse_by_data(self, **kwargs):
        # Настоящий отказ по данным от самой базы, а не выдуманное исключение: предмет
        # проверки — как именно драйвер его заворачивает и распознаём ли мы это.
        # Приведение нечисловой строки к integer даёт InvalidTextRepresentationError,
        # который и есть подкласс asyncpg DataError.
        await self.session.execute(text("SELECT 'не число'::integer"))

    monkeypatch.setattr(SubscriptionRepository, "activate_or_extend", refuse_by_data)

    response = await client.post("/webhook/payment", json=webhook_body())

    assert response.status_code == 200, "постоянный отказ базы не повод просить банк повторить"
    assert response.json()["status"] == "rejected"
    assert response.json()["errors"] == ["payload_rejected_by_database"]
    # Транзакция откатилась целиком: ни платежа, ни подписки.
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0
    # А факт обращения сохранён — журнал живёт своей транзакцией.
    assert await scalar("SELECT status FROM webhook_events ORDER BY id DESC LIMIT 1") == "failed"


async def test_temporary_database_failure_asks_the_bank_to_retry(client, user, monkeypatch):
    """Обратная сторона: обрыв соединения — это 5xx, иначе платёж потеряется молча.

    Без этой половины мутация «считать постоянным всё подряд» осталась бы незамеченной.
    """

    async def drop_connection(self, **kwargs):
        await self.session.execute(text("SELECT pg_terminate_backend(pg_backend_pid())"))

    monkeypatch.setattr(SubscriptionRepository, "activate_or_extend", drop_connection)

    response = await client.post("/webhook/payment", json=webhook_body())

    assert response.status_code == 500, "временный сбой обязан просить повтор"
    assert await scalar("SELECT count(*) FROM payments") == 0
