"""Данные, которые ломали сервис.

Всё в этом файле — регрессии по найденным дефектам. Общее у них одно: значение приходило
извне, доходило до базы и роняло вставку. Ответом был 500, а 500 для банка означает
«повтори запрос», то есть сервис сам просил ретраить то, что не пройдёт никогда.

Проверяется не только код ответа, но и то, что уведомление осталось в журнале: именно это
свойство ломалось в первую очередь, а ради него журнал и заведён.
"""

from __future__ import annotations

import random
import string

import pytest

from app.core.config import get_settings
from tests.conftest import create_user, execute, scalar, webhook_body


@pytest.mark.parametrize(
    ("forwarded", "expected_ip"),
    [
        ("not-an-ip", "127.0.0.1"),
        ("unknown", "127.0.0.1"),
        ("", "127.0.0.1"),
        ("_hidden", "127.0.0.1"),
        ("999.999.999.999", "127.0.0.1"),
        ("127.0.0.1:8080", "127.0.0.1"),
        # Здесь первый элемент как раз валиден, а пустой — второй. Его и записываем:
        # прокси ставит свой адрес первым, всё остальное пришло от клиента.
        ("10.0.0.1, ", "10.0.0.1"),
    ],
    ids=[
        "мусор",
        "unknown по RFC 7239",
        "пусто",
        "обфусцированный id",
        "не IP",
        "адрес с портом",
        "валидный первый, пустой второй",
    ],
)
async def test_broken_forwarded_for_does_not_break_processing(
    client, user, forwarded, expected_ip, monkeypatch
):
    """X-Forwarded-For полностью под контролем отправителя, а колонка имеет тип inet.

    Непроверенное значение роняло INSERT в журнал, то есть один заголовок останавливал
    приём платежей целиком.

    Доверие к прокси включается принудительно, и без этого тест не проверял ничего:
    по умолчанию заголовок вообще не читается, поэтому мусор в нём до разбора не доходил
    и проверку адреса можно было снять, не уронив ни одного случая.
    """
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", True)

    response = await client.post(
        "/webhook/payment", json=webhook_body(), headers={"X-Forwarded-For": forwarded}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    assert await scalar("SELECT count(*) FROM webhook_events") == 1
    # Непригодное значение отброшено, а не записано: тогда в журнал идёт адрес соединения.
    assert str(await scalar("SELECT request_ip FROM webhook_events")) == expected_ip


async def test_forwarded_for_is_ignored_unless_a_proxy_is_trusted(client, user):
    """Заголовок под контролем отправителя, поэтому по умолчанию он ничего не значит.

    Пока он принимался безусловно, любой клиент подставлял себе любой адрес — и в журнал
    уведомлений, и в лог неудачного входа в админку. То есть единственный след, по которому
    разбирают подбор пароля, писал сам подбирающий.
    """
    await client.post(
        "/webhook/payment", json=webhook_body(), headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"}
    )

    assert str(await scalar("SELECT request_ip FROM webhook_events")) == "127.0.0.1"


async def test_trusted_proxy_header_is_still_read(client, user, monkeypatch):
    """Обратная сторона: за настоящим прокси адрес соединения — это адрес прокси.

    Настройка включается там, где наружу смотрит наш ingress и сам переписывает заголовок.
    Берётся первый адрес слева: его подставил прокси, всё остальное пришло от клиента.
    """
    monkeypatch.setattr(get_settings(), "trust_proxy_headers", True)

    await client.post(
        "/webhook/payment", json=webhook_body(), headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"}
    )

    assert str(await scalar("SELECT request_ip FROM webhook_events")) == "203.0.113.7"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount", 2**31),
        ("amount", 2**63),
        ("amount", 10**30),
        ("user_id", 2**63),
        ("user_id", 10**30),
    ],
    ids=["amount 2^31", "amount 2^63", "amount 10^30", "user_id 2^63", "user_id 10^30"],
)
async def test_values_beyond_column_limits_are_rejected_not_retried(client, user, field, value):
    """Схема обязана отбивать то, что база физически не примет.

    Иначе значение проходит валидацию, роняет INSERT, банк получает 5xx и уходит
    в бесконечный ретрай: платёж не создаётся никогда, а журнал растёт на каждой попытке.
    """
    response = await client.post("/webhook/payment", json=webhook_body(**{field: value}))

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert any(field in message for message in response.json()["errors"])
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_repeated_poisoned_webhook_does_not_pile_up_received_events(client, user):
    """Ядовитое уведомление должно ложиться как failed, а не копиться в статусе received.

    Оператор фильтрует журнал по ошибкам разбора: строка в received для него невидима,
    то есть проблема прячется именно от того инструмента, который для неё сделан.
    """
    for _ in range(3):
        await client.post("/webhook/payment", json=webhook_body(amount=2**31))

    assert await scalar("SELECT count(*) FROM webhook_events WHERE status = 'failed'") == 3
    assert await scalar("SELECT count(*) FROM webhook_events WHERE status = 'received'") == 0


@pytest.mark.parametrize(
    ("case", "raw"),
    [
        (
            "нулевой байт",
            b'{"payment_id": "bad\\u0000id", "user_id": 42, "amount": 4900, "status": "CONFIRMED"}',
        ),
        ("суррогат", b'{"payment_id": "bad\\ud800id", "user_id": 42, "amount": 4900, "status": "CONFIRMED"}'),
    ],
    ids=["нулевой байт", "суррогат"],
)
async def test_unstorable_payment_id_is_rejected_not_rewritten(client, user, case, raw):
    """Postgres не примет ни \\u0000, ни одиночный суррогат — ни в jsonb, ни в text.

    Раньше нулевой байт молча вырезался, и уведомление обрабатывалось под переписанным
    идентификатором: для банка это два разных платежа, второй получал бы ответ «уже
    обрабатывали», деньги списаны, доступа нет. Суррогат вообще ронял запрос в 500,
    причём до записи в журнал.

    Правильный ответ — честный отказ: чинить идентификатор за банк нельзя.
    """
    response = await client.post(
        "/webhook/payment", content=raw, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert any("payment_id" in message for message in response.json()["errors"])
    assert await scalar("SELECT count(*) FROM payments") == 0
    # Само обращение при этом сохранено: журнал обязан пережить любое тело.
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


async def test_unstorable_text_in_other_fields_is_survivable(client, user):
    """Суррогат в постороннем поле не должен ронять приём: тело ляжет в журнал очищенным."""
    raw = (
        b'{"payment_id": "ok-1", "user_id": 42, "amount": 4900, '
        b'"status": "CONFIRMED", "note": "bad\\ud800note"}'
    )

    response = await client.post(
        "/webhook/payment", content=raw, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


@pytest.mark.parametrize(
    ("case", "raw"),
    [
        ("NaN", b'{"payment_id":"n","user_id":42,"amount":1,"status":"CONFIRMED","x":NaN}'),
        ("Infinity", b'{"payment_id":"n","user_id":42,"amount":1,"status":"CONFIRMED","x":Infinity}'),
        ("-Infinity", b'{"payment_id":"n","user_id":42,"amount":1,"status":"CONFIRMED","x":-Infinity}'),
        ("1e400", b'{"payment_id":"n","user_id":42,"amount":1,"status":"CONFIRMED","x":1e400}'),
        ("NaN в amount", b'{"payment_id":"n","user_id":42,"amount":NaN,"status":"CONFIRMED"}'),
    ],
    ids=["NaN", "Infinity", "-Infinity", "1e400", "NaN в amount"],
)
async def test_numbers_postgres_cannot_store_are_rejected(client, user, case, raw):
    """Третий класс значений, которые JSON разрешает, а jsonb не принимает.

    ``json.loads`` принимает NaN и Infinity по умолчанию, а ``1e400`` молча превращает
    в бесконечность. Любое из них роняло вставку в журнал: 500, ноль записей, и повтор,
    который не пройдёт никогда. Числа обходили чистку, потому что она занималась строками.
    """
    response = await client.post(
        "/webhook/payment", content=raw, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["errors"] == ["unsupported_number"]
    assert await scalar("SELECT count(*) FROM webhook_events") == 1
    assert await scalar("SELECT count(*) FROM payments") == 0


@pytest.mark.parametrize("length", [256, 2700, 3000, 20000], ids=["256", "2700", "3000", "20000"])
async def test_incompressible_long_payment_id_does_not_lose_the_notification(client, user, length):
    """``event_key`` пишется в журнал до валидации, а на нём btree-индекс.

    Индексная запись в Postgres не может быть длиннее примерно 2700 байт, поэтому длинный
    идентификатор ронял INSERT в журнал: 500 и ни одной строки в базе — при списанных
    деньгах. Длину задаёт отправитель, так что защита обязана быть на нашей стороне.

    Строка здесь намеренно несжимаемая: btree сжимает значения, и повторяющиеся символы
    той же длины проходили. Баг воспроизводился только на случайных данных, из-за чего
    первая же проверка «строкой из одинаковых букв» показывала, что всё в порядке.
    """
    payment_id = "".join(random.Random(length).choices(string.ascii_letters + string.digits, k=length))

    response = await client.post("/webhook/payment", json=webhook_body(payment_id))

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert await scalar("SELECT count(*) FROM webhook_events") == 1
    # Ключ обрезан до предела схемы, но поиск по нему остаётся возможен.
    assert await scalar("SELECT length(event_key) FROM webhook_events") == 255
    # Полное тело при этом сохранено целиком — обрезка коснулась только ключа.
    assert await scalar("SELECT length(raw_payload->>'payment_id') FROM webhook_events") == length


async def test_known_payment_with_unknown_user_is_a_duplicate_not_a_probe(client, user):
    """Идемпотентность проверяется раньше существования пользователя.

    Наоборот было так: известный payment_id с несуществующим user_id уходил в
    user_not_found. Отсюда две беды сразу — ответ различал заведённого пользователя
    и незаведённого, давая бесплатный перебор без побочных эффектов, и подмена под уже
    принятым идентификатором в журнал не попадала, потому что сверка до неё не доходила.
    """
    await client.post("/webhook/payment", json=webhook_body("known", user_id=42, amount=4900))

    response = await client.post("/webhook/payment", json=webhook_body("known", user_id=987654))

    assert response.json()["status"] == "duplicate", "несуществующий юзер не должен быть отличим"
    errors = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert any("user_id_mismatch" in message for message in errors), errors
    assert await scalar("SELECT count(*) FROM payments") == 1


async def test_huge_integer_literal_is_rejected(client, user):
    """Целый литерал длиннее 4300 цифр: ``int()`` бросает голый ValueError.

    ``JSONDecodeError`` — подкласс ``ValueError``, но не наоборот, поэтому исключение
    улетало наружу необработанным. И падало это до проверки подписи, хотя докстринг рядом
    обещает, что неподписанный запрос не доходит до логики при любом содержимом.
    """
    raw = b'{"payment_id":"big","user_id":' + b"9" * 5000 + b',"amount":1,"status":"CONFIRMED"}'

    response = await client.post(
        "/webhook/payment", content=raw, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


async def test_ignored_status_does_not_hide_a_mismatch(client, user):
    """Сверку повтора нельзя обойти сменой статуса.

    Проверка статуса стоит раньше поиска платежа, поэтому подмена user_id и суммы под
    известным payment_id проходила бесследно: достаточно было поставить любой статус,
    кроме CONFIRMED.
    """
    await create_user(43)
    await client.post("/webhook/payment", json=webhook_body("swap", user_id=42, amount=4900))

    response = await client.post(
        "/webhook/payment", json=webhook_body("swap", user_id=43, amount=1, status="REFUNDED")
    )

    assert response.json()["status"] == "ignored"
    errors = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert any("user_id" in message for message in errors), errors
    assert any("amount" in message for message in errors), errors


async def test_deeply_nested_payload_is_rejected_not_crashed(client, user):
    """Глубину стека при разборе задаёт отправитель.

    Несколько килобайт вида ``[[[[...`` роняли и разбор, и обход тела: 500, пустой журнал
    и указание банку повторить запрос, который не пройдёт никогда.
    """
    raw = (b"[" * 5000) + (b"]" * 5000)

    response = await client.post(
        "/webhook/payment", content=raw, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


async def test_oversized_body_is_refused_without_buffering(client, user):
    """Ручка открыта наружу и не аутентифицирована, а тело целиком уезжает в память."""
    raw = b'{"payment_id": "big", "user_id": 42, "amount": 1, "status": "CONFIRMED", "pad": "'
    raw += b"x" * (2 * 1024 * 1024) + b'"}'

    response = await client.post(
        "/webhook/payment", content=raw, headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["body_too_large"]
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_duplicate_with_different_data_is_flagged(client, user):
    """Идемпотентность обязана сверять то, что схлопывает.

    ``ON CONFLICT DO NOTHING`` дедуплицирует по ключу и содержимое не смотрит, поэтому
    повтор с подменёнными пользователем и суммой был неотличим от честного: тот же ответ
    duplicate и ни следа в журнале. Записанный платёж при этом не меняется — он
    неизменяемый, — но расхождение обязано быть видно.
    """
    await create_user(43)
    await client.post("/webhook/payment", json=webhook_body("mix", user_id=42, amount=4900))

    response = await client.post("/webhook/payment", json=webhook_body("mix", user_id=43, amount=1))

    assert response.json()["status"] == "duplicate"
    assert await scalar("SELECT user_id FROM payments WHERE payment_id = 'mix'") == 42
    assert await scalar("SELECT amount FROM payments WHERE payment_id = 'mix'") == 4900

    # Наружу не уходит ничего: ни значений, ни самого факта расхождения. Даже маркер был
    # бинарным оракулом — перебирая user_id и amount под известным payment_id, посторонний
    # угадывал их по появлению и исчезновению маркера в ответе.
    assert response.json()["errors"] == []
    assert "4900" not in response.text

    # Подробности при этом сохранены — оператору они нужны.
    errors = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert any("user_id" in message for message in errors), errors
    assert any("amount" in message for message in errors), errors


async def test_paid_user_without_subscription_is_detected(client, user):
    """«Деньги есть, доступа нет», возникшее в обход сервиса, не должно выглядеть нормой.

    Изнутри приложения это состояние недостижимо — транзакция одна на обе записи. Но строку
    подписки можно удалить руками, восстановлением из бэкапа или стиранием по требованию
    пользователя, и тогда повтор от банка его не чинит: ключ идемпотентности защищает
    платёж, а доступ лежит в другой таблице.

    Ответ при этом остаётся 200 duplicate — банку повторять действительно нечего. Но
    аномалия обязана быть видна тому, кто разбирает журнал.
    """
    await client.post("/webhook/payment", json=webhook_body("paid"))
    await execute("DELETE FROM subscriptions WHERE user_id = 42")

    response = await client.post("/webhook/payment", json=webhook_body("paid"))

    assert response.json()["status"] == "duplicate"
    assert response.json()["subscription_expires_at"] is None
    # И в ответе тоже: «duplicate, ошибок нет, дата null» неотличимо от штатного повтора,
    # то есть авария при списанных деньгах выглядела бы как нормальная работа.
    assert response.json()["errors"] == ["subscription_missing_for_paid_user"]
    errors = await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert "subscription_missing_for_paid_user" in errors, errors


async def test_normal_duplicate_is_not_reported_as_anomaly(client, user):
    """Обратная сторона: обычный повтор не должен поднимать тревогу — ни в ответе, ни в журнале."""
    await client.post("/webhook/payment", json=webhook_body("fine"))

    response = await client.post("/webhook/payment", json=webhook_body("fine"))

    assert response.json()["status"] == "duplicate"
    assert response.json()["errors"] == []
    assert await scalar("SELECT data_errors FROM webhook_events ORDER BY id DESC LIMIT 1") == []


async def test_duplicate_answer_does_not_depend_on_supplied_user(client, user):
    """Ответ на повтор обязан зависеть только от payment_id.

    Дата бралась по user_id **из запроса**, а не по владельцу платежа. Под одним известным
    идентификатором платежа перебором user_id вычитывались и список существующих людей,
    и срок подписки каждого — на неаутентифицированной ручке.
    """
    await create_user(43)
    await client.post("/webhook/payment", json=webhook_body("known", user_id=42))
    # У 43 своя подписка с заведомо другой датой.
    await client.post("/webhook/payment", json=webhook_body("other", user_id=43))

    mine = await client.post("/webhook/payment", json=webhook_body("known", user_id=42))
    probe = await client.post("/webhook/payment", json=webhook_body("known", user_id=43))

    assert mine.json()["status"] == probe.json()["status"] == "duplicate"
    assert probe.json()["subscription_expires_at"] == mine.json()["subscription_expires_at"]


async def test_secret_headers_are_masked_by_default(client, user):
    """Разрешительный список: неизвестное имя заголовка маскируется, а не сохраняется.

    Секрет приходит под тем именем, которое выбрал банк. Запретительный список из трёх
    позиций пропускал X-Api-Key в базу открытым текстом и показывал его в админке.
    """
    await client.post(
        "/webhook/payment",
        json=webhook_body(),
        headers={
            "X-Api-Key": "SUPER-SECRET-BANK-KEY",
            "X-Auth-Token": "another-secret",
            "Authorization": "Bearer token",
            "User-Agent": "bank-webhook/1.0",
        },
    )

    headers = await scalar("SELECT headers FROM webhook_events ORDER BY id DESC LIMIT 1")
    assert headers["x-api-key"] == "***"
    assert headers["x-auth-token"] == "***"
    assert headers["authorization"] == "***"
    # Полезное для разбора инцидента остаётся читаемым.
    assert headers["user-agent"] == "bank-webhook/1.0"


async def test_processed_event_keeps_its_history_after_reprocess(client, user, auth_headers):
    """Журнал не должен переписывать историю.

    Переобработка уже проведённого платежа возвращает duplicate. Без защиты строка,
    которая на самом деле создала платёж, начинала утверждать, что была повтором,
    а processed_at съезжало на время нажатия кнопки.
    """
    first = await client.post("/webhook/payment", json=webhook_body())
    event_id = first.json()["event_id"]
    processed_at = await scalar("SELECT processed_at FROM webhook_events WHERE id = :id", id=event_id)

    again = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert again.json()["status"] == "duplicate"
    assert await scalar("SELECT status FROM webhook_events WHERE id = :id", id=event_id) == "processed"
    assert (
        await scalar("SELECT processed_at FROM webhook_events WHERE id = :id", id=event_id)
    ) == processed_at


async def test_successful_reprocess_clears_the_old_error(client, user, auth_headers):
    """Решённая проблема не должна оставаться в журнале как открытая.

    Пустой список ошибок раньше превращался в None и означал «не трогай поле», поэтому
    после успешной переобработки на событии оставалось user_not_found: платёж проведён,
    а рядом висит ошибка, которой больше нет. Оператор, фильтрующий по data_errors,
    видел бы её как незакрытую.
    """
    failed = await client.post("/webhook/payment", json=webhook_body("late", user_id=777))
    event_id = failed.json()["event_id"]
    assert await scalar("SELECT data_errors FROM webhook_events WHERE id = :id", id=event_id) == [
        "user_not_found"
    ]

    await create_user(777)
    again = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert again.json()["status"] == "processed"
    assert await scalar("SELECT data_errors FROM webhook_events WHERE id = :id", id=event_id) == []


async def test_nul_byte_in_unparsable_body_is_survivable(client, user):
    """Та же проблема во второй ветке: тело не разобралось и сохраняется строкой."""
    response = await client.post(
        "/webhook/payment",
        content=b'{"a": "b\x00c"',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["invalid_json"]
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


async def test_nesting_over_the_limit_is_rejected_before_it_reaches_the_stack(client, user):
    """Настройка MAX_JSON_DEPTH должна работать сама по себе, а не через RecursionError.

    Единственная проверка глубины слала пять тысяч скобок — такое тело падает на пределе
    рекурсии интерпретатора и отбивается по совсем другой причине. То есть значение
    настройки можно было снять целиком, и ни один тест не заметил бы: обход тела остался
    бы рекурсивным, а тело поглубже уронило бы запрос уже не проверкой, а стеком.
    """
    depth = get_settings().max_json_depth + 5
    body = "[" * depth + "]" * depth

    response = await client.post(
        "/webhook/payment", content=body.encode(), headers={"content-type": "application/json"}
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["payload_too_deep"]
    assert await scalar("SELECT count(*) FROM webhook_events") == 1


async def test_nesting_just_under_the_limit_is_accepted(client, user):
    """Обратная сторона: граница не должна отбивать то, что в неё укладывается."""
    depth = get_settings().max_json_depth - 2
    body = '{"payment_id":"deep","user_id":42,"amount":1,"status":"CONFIRMED","x":'
    body += "[" * depth + "]" * depth + "}"

    response = await client.post(
        "/webhook/payment", content=body.encode(), headers={"content-type": "application/json"}
    )

    assert response.json()["status"] == "processed"


async def test_whitespace_only_payment_id_is_refused(client, user):
    """После обрезки краёв от такого идентификатора не остаётся ничего.

    Без явной проверки в базу ушла бы пустая строка — валидный с точки зрения длины,
    но бессмысленный ключ идемпотентности, под который схлопнулись бы все такие уведомления.
    """
    response = await client.post("/webhook/payment", json=webhook_body("   \t  "))

    assert response.json()["status"] == "rejected"
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_numeric_payment_id_still_lands_in_the_journal_key(client, user):
    """Банк вправе прислать идентификатор числом, и найти такое событие всё равно нужно.

    Ключ журнала заполняется до валидации, из сырого тела: если пропускать только строки,
    уведомление ляжет в журнал без ключа, и в админке его не найти поиском.
    """
    await client.post("/webhook/payment", json=webhook_body(payment_id=12345))

    assert await scalar("SELECT event_key FROM webhook_events ORDER BY id DESC LIMIT 1") == "12345"


async def test_oversized_body_is_not_reported_as_a_signature_problem(client, user, monkeypatch):
    """Тело, которое мы не дочитали, нечем проверить — и обвинять отправителя не в чем.

    Подпись считается от тела целиком. Если тело обрезано по лимиту, сравнение заведомо
    не сойдётся, и уведомление получило бы 401 «подпись не совпала» — то есть мы сказали бы
    банку неправду про его подпись вместо правды про свой лимит.
    """
    settings = get_settings()
    monkeypatch.setattr(settings, "webhook_signature_enabled", True)
    monkeypatch.setattr(settings, "webhook_signature_secret", "test-secret")

    response = await client.post(
        "/webhook/payment",
        content=b"x" * (settings.max_body_bytes + 100),
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 200
    assert response.json()["errors"] == ["body_too_large"]
    assert await scalar("SELECT signature_valid FROM webhook_events ORDER BY id DESC LIMIT 1") is None


async def test_nesting_exactly_at_the_limit_is_accepted(client, user):
    """Настройка обязана значить ровно то, что написано: MAX_JSON_DEPTH=64 пропускает 64.

    Проверка глубины сравнивалась с самим потолком, а счётчик останавливается, едва его
    достигнув, — поэтому фактический максимум был на единицу меньше объявленного, и тело
    допустимой глубины отбивалось. Соседний тест берёт запас в два уровня и границу
    не задевает, так что съехавший на единицу предел никто бы не заметил.
    """
    depth = get_settings().max_json_depth
    # Тело вебхука — это объект, то есть первый уровень вложенности уже занят им самим.
    body = '{"payment_id":"edge","user_id":42,"amount":1,"status":"CONFIRMED","x":'
    body += "[" * (depth - 1) + "]" * (depth - 1) + "}"

    response = await client.post(
        "/webhook/payment", content=body.encode(), headers={"content-type": "application/json"}
    )

    assert response.json()["status"] == "processed"
