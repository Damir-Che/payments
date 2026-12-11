"""Админ-API: списки, пагинация и переобработка уведомления."""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from tests.conftest import create_user, execute, scalar, webhook_body


async def test_admin_endpoints_require_token(client):
    response = await client.post("/payments/filter", json={})
    assert response.status_code == 401


@pytest.mark.parametrize(
    "header",
    [
        "local-dev-token",
        "Bearer local-dev-tokenX",
        "Bearer local-dev-toke",
        "Bearer ",
        "Basic local-dev-token",
        "",
    ],
    ids=[
        "без схемы",
        "лишний символ",
        "обрезанный токен",
        "пустой токен",
        "чужая схема",
        "пустой заголовок",
    ],
)
async def test_almost_right_token_does_not_open_the_door(client, header):
    """Единственной проверкой было «нет заголовка → 401».

    С таким покрытием подмена сравнения на ``startswith("Bearer ")`` не уронила бы
    ни одного теста — при том что этим токеном закрыт весь список платежей.
    """
    response = await client.post(
        "/payments/filter", json={}, headers={"Authorization": header} if header else {}
    )
    assert response.status_code == 401


async def test_correct_token_opens_it(client):
    """Обратная сторона: проверка не должна отбивать верный токен."""
    settings = get_settings()
    response = await client.post(
        "/payments/filter", json={}, headers={"Authorization": f"Bearer {settings.admin_token}"}
    )
    assert response.status_code == 200


@pytest.mark.parametrize(
    "template",
    ["bearer {token}", "BEARER {token}", "Bearer {token} ", "Bearer  {token}"],
    ids=["нижний регистр", "верхний регистр", "хвостовой пробел", "двойной пробел"],
)
async def test_token_is_read_by_the_standard(client, template):
    """Написание заголовка по RFC 7235 обязано приниматься.

    Имя схемы там объявлено регистронезависимым, а пробелы вокруг значения — незначащими.
    Пока заголовок собирался строкой «Bearer <токен>» и сравнивался целиком, клиент,
    нормализующий заголовки в нижний регистр, получал молчаливый 401 на верном токене —
    и отличить это от неправильного токена было нечем.
    """
    settings = get_settings()
    response = await client.post(
        "/payments/filter",
        json={},
        headers={"Authorization": template.format(token=settings.admin_token)},
    )

    assert response.status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"user_id": 99999999999999999999999},
        {"id": 99999999999999999999},
        {"pagination": {"page": 100000000000000000000}},
        {"pagination": {"limit": 99999999999999999999}},
    ],
    ids=["user_id за int64", "id за int64", "page за int64", "limit за int64"],
)
async def test_numbers_beyond_column_limits_are_refused_not_crashed(client, auth_headers, body):
    """Число без верхней границы уезжало в bigint-параметр и роняло запрос.

    Админка получала 500 на то, что должно быть обычной пустой выборкой, — при том что
    в проекте есть отдельное правило: 5xx означает «мы честно не справились».
    """
    response = await client.post("/payments/filter", json=body, headers=auth_headers)
    assert response.status_code == 422


async def test_reprocess_with_absurd_id_is_refused_not_crashed(client, auth_headers):
    response = await client.post(
        "/webhook_events/99999999999999999999999/reprocess", json={}, headers=auth_headers
    )
    assert response.status_code == 422


async def test_login_returns_token(client):
    settings = get_settings()
    response = await client.post(
        "/auth/login", json={"login": settings.admin_login, "password": settings.admin_password}
    )

    assert response.status_code == 200
    assert response.json()["token"] == settings.admin_token


async def test_login_rejects_wrong_password(client):
    response = await client.post("/auth/login", json={"login": "admin", "password": "nope"})
    assert response.status_code == 401


async def test_login_rejects_non_ascii_password(client):
    """Регрессия: пароль с кириллицей ронял вход в 500 вместо 401.

    ``hmac.compare_digest`` для str поддерживает только ASCII, поэтому сравнивать
    нужно байты. Проверка отдельная от предыдущей: та ловит логику, эта — способ сравнения.
    """
    response = await client.post("/auth/login", json={"login": "admin", "password": "пароль"})
    assert response.status_code == 401


async def test_payments_filter_returns_collection_and_pagination(client, user, auth_headers):
    for index in range(3):
        await client.post("/webhook/payment", json=webhook_body(f"p-{index}"))

    response = await client.post(
        "/payments/filter", json={"pagination": {"page": 1, "limit": 2}}, headers=auth_headers
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body["collection"]) == 2
    assert body["pagination"] == {"page": 1, "pages": 2, "items": 3, "limit": 2}


async def test_empty_result_reports_zero_pages(client, user, auth_headers):
    """Пустая выборка — это items=0 и pages=0, а не «одна пустая страница»."""
    response = await client.post("/payments/filter", json={"user_id": 999}, headers=auth_headers)

    assert response.json()["collection"] == []
    assert response.json()["pagination"]["items"] == 0
    assert response.json()["pagination"]["pages"] == 0


async def test_page_beyond_the_last_one_is_empty_but_valid(client, user, auth_headers):
    await client.post("/webhook/payment", json=webhook_body("p-1"))

    response = await client.post(
        "/payments/filter", json={"pagination": {"page": 99, "limit": 20}}, headers=auth_headers
    )

    assert response.status_code == 200
    assert response.json()["collection"] == []
    assert response.json()["pagination"]["items"] == 1


async def test_oversized_limit_is_refused(client, user, auth_headers):
    """Верхняя граница отбивается валидацией, а не вычиткой всей таблицы в память."""
    response = await client.post(
        "/payments/filter", json={"pagination": {"page": 1, "limit": 100_000}}, headers=auth_headers
    )

    assert response.status_code == 422


async def test_payments_filter_by_user(client, user, auth_headers):
    await create_user(43)
    await client.post("/webhook/payment", json=webhook_body("p-42", user_id=42))
    await client.post("/webhook/payment", json=webhook_body("p-43", user_id=43))

    response = await client.post("/payments/filter", json={"user_id": 43}, headers=auth_headers)

    assert [item["payment_id"] for item in response.json()["collection"]] == ["p-43"]


async def test_subscriptions_filter_by_active(client, user, auth_headers):
    await client.post("/webhook/payment", json=webhook_body())

    active = await client.post("/subscriptions/filter", json={"active": True}, headers=auth_headers)
    inactive = await client.post("/subscriptions/filter", json={"active": False}, headers=auth_headers)

    assert active.json()["pagination"]["items"] == 1
    assert inactive.json()["pagination"]["items"] == 0


async def test_webhook_events_filter_by_status(client, user, auth_headers):
    await client.post("/webhook/payment", json=webhook_body())
    await client.post("/webhook/payment", json=webhook_body())

    response = await client.post("/webhook_events/filter", json={"status": "duplicate"}, headers=auth_headers)

    body = response.json()
    assert body["pagination"]["items"] == 1
    assert body["collection"][0]["raw_payload"]["payment_id"] == "abc-123"


async def test_reprocess_completes_event_that_failed_earlier(client, user, auth_headers):
    """Сценарий из жизни: уведомление пришло раньше, чем пользователь появился в базе."""
    failed = await client.post("/webhook/payment", json=webhook_body("late", user_id=777))
    event_id = failed.json()["event_id"]
    assert failed.json()["status"] == "rejected"

    await create_user(777)

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["status"] == "processed"
    assert await scalar("SELECT count(*) FROM payments WHERE payment_id = 'late'") == 1


async def test_reprocess_of_processed_event_is_safe(client, user, auth_headers):
    """Повторный разбор уже проведённого платежа упирается в тот же уникальный индекс."""
    first = await client.post("/webhook/payment", json=webhook_body())
    event_id = first.json()["event_id"]

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.json()["status"] == "duplicate"
    assert await scalar("SELECT count(*) FROM payments") == 1


async def test_reprocess_unknown_event_returns_404(client, auth_headers):
    response = await client.post("/webhook_events/999999/reprocess", json={}, headers=auth_headers)
    assert response.status_code == 404


async def test_reprocess_of_unparsable_event_stays_rejected(client, user, auth_headers):
    """Битое тело не станет разбираемым оттого, что его разобрали второй раз.

    Ответ должен быть тем же, что и в первый раз, и с той же формулировкой ошибки:
    иначе в админке рядом с одной записью со временем оказываются два разных объяснения.
    """
    broken = await client.post("/webhook/payment", json={"payment_id": "x"})
    event_id = broken.json()["event_id"]

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert response.json()["errors"] == broken.json()["errors"]
    assert await scalar("SELECT count(*) FROM payments") == 0


async def test_reprocess_requires_token(client, user):
    response = await client.post("/webhook_events/1/reprocess", json={})
    assert response.status_code == 401


async def test_cleaned_up_payload_cannot_be_reprocessed(client, user, auth_headers):
    """Переобработка не должна подменять ключ идемпотентности.

    В журнал тело кладётся очищенным: Postgres не примет нулевой байт, а сохранить
    испорченное уведомление важнее, чем сохранить дословно. Живой запрос с таким
    payment_id отбивается — подменять символ в ключе нельзя, иначе два разных платежа
    банка станут одним. Разбор очищенной копии обходит эту границу на один клик позже:
    платёж прошёл бы под идентификатором, которого у банка нет, а настоящее уведомление
    получило бы «уже обрабатывали» при списанных деньгах и закрытом доступе.
    """
    broken = await client.post("/webhook/payment", json=webhook_body("nul-here\x00"))
    event_id = broken.json()["event_id"]
    assert broken.json()["status"] == "rejected"

    response = await client.post(f"/webhook_events/{event_id}/reprocess", json={}, headers=auth_headers)

    assert response.status_code == 409
    assert await scalar("SELECT count(*) FROM payments") == 0
    assert await scalar("SELECT count(*) FROM subscriptions") == 0


@pytest.mark.parametrize(
    "body",
    [
        {"event_key": "a\x00b"},
        {"status": "a\x00b"},
    ],
    ids=["нулевой байт в ключе", "нулевой байт в статусе"],
)
async def test_unstorable_text_in_filters_is_refused_not_crashed(client, auth_headers, body):
    """Значение, которого не может быть в text-колонке, роняло запрос уже в драйвере.

    Ровно эта защита стояла на вебхуке — и только на нём. Фильтр принимает такой же
    внешний ввод, поэтому админка получала 500 там, где ждала пустую выборку.
    """
    response = await client.post("/webhook_events/filter", json=body, headers=auth_headers)
    assert response.status_code == 422


async def test_lone_surrogate_in_filter_is_refused_not_crashed(client, auth_headers):
    """Тот же класс отказа, но прислать его можно только сырым телом.

    Одинокий суррогат — валидный JSON и невалидный UTF-8, поэтому обычный клиент его
    даже не закодирует. Банк или атакующий пишет в сокет что хочет, так что проверка
    обязана быть.
    """
    body = b'{"event_key": "a\\ud800b"}'

    response = await client.post(
        "/webhook_events/filter",
        content=body,
        headers={**auth_headers, "content-type": "application/json"},
    )

    assert response.status_code == 422


async def test_events_with_errors_can_be_found(client, user, auth_headers):
    """Расхождения лежат в data_errors у событий, которые сами выглядят благополучно.

    Повтор с подменённой суммой — это статус duplicate, самый многочисленный в журнале.
    Без фильтра по наличию ошибок найти такое можно было только пролистав всё глазами.
    """
    await client.post("/webhook/payment", json=webhook_body("x-1"))
    await client.post("/webhook/payment", json=webhook_body("x-1", amount=999))

    with_errors = await client.post("/webhook_events/filter", json={"has_errors": True}, headers=auth_headers)
    without = await client.post("/webhook_events/filter", json={"has_errors": False}, headers=auth_headers)

    assert with_errors.json()["pagination"]["items"] == 1
    assert with_errors.json()["collection"][0]["status"] == "duplicate"
    assert without.json()["pagination"]["items"] == 1


async def test_revoked_subscription_is_not_listed_as_active(client, user, auth_headers):
    """Отозванная подписка со сроком в будущем не должна считаться действующей.

    Фильтр «действует» сверяет и дату, и статус. Проверка статуса не была покрыта ничем:
    её можно было снять, и оператор увидел бы отозванный доступ в списке активных.
    """
    await client.post("/webhook/payment", json=webhook_body())
    await execute("UPDATE subscriptions SET status = 'expired'")

    active = await client.post("/subscriptions/filter", json={"active": True}, headers=auth_headers)
    inactive = await client.post("/subscriptions/filter", json={"active": False}, headers=auth_headers)

    assert active.json()["pagination"]["items"] == 0
    assert inactive.json()["pagination"]["items"] == 1


async def test_refusals_share_one_shape(client, auth_headers):
    """Форма отказа одна на все ручки, и её разбирает админка.

    Раньше 401, 404 и 409 приходили как {"detail": ...}, а 422 и 500 — как {"errors": [...]}.
    Панель разбирала обе формы, причём одну из них — уже несуществующую.
    """
    unauthorized = await client.post("/payments/filter", json={})
    not_found = await client.post("/webhook_events/999999/reprocess", json={}, headers=auth_headers)
    unprocessable = await client.post(
        "/payments/filter", json={"pagination": {"limit": 100_000}}, headers=auth_headers
    )

    for response, code in ((unauthorized, 401), (not_found, 404), (unprocessable, 422)):
        assert response.status_code == code
        body = response.json()
        assert body["status"] == "error", body
        assert body["errors"] and all(isinstance(item, str) for item in body["errors"]), body

    # Заголовок исключения переживает единый формат: без него 401 перестаёт быть полноценным.
    assert unauthorized.headers["WWW-Authenticate"] == "Bearer"
