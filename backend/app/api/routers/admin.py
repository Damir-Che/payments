"""Админ-API.

Списки отдаются через POST /{resource}/filter, а не через GET с query-строкой. Причина
практическая: фильтров много, среди них даты и массивы, и в теле запроса они выражаются
честными типами, а не строками, которые потом надо разбирать обратно.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from app.api.deps import SessionDep, SettingsDep, require_admin
from app.core.config import Settings
from app.core.db import transaction
from app.core.limits import MAX_INT8
from app.core.logging import get_logger
from app.models import EventStatus
from app.repositories import PaymentRepository, SubscriptionRepository, WebhookEventRepository
from app.schemas.admin import (
    PaymentsCollection,
    PaymentsFilterRequest,
    SubscriptionsCollection,
    SubscriptionsFilterRequest,
    WebhookEventsCollection,
    WebhookEventsFilterRequest,
)
from app.schemas.webhook import ErrorResponse, PaymentWebhookResponse
from app.use_cases.parse_and_process import parse_and_process

# Ответ 401 объявлен на роутере целиком: он возможен на каждой ручке, потому что
# зависимость с проверкой токена висит здесь же. Без этого схема API обещала бы,
# что админ-ручки отвечают только 200 и 422.
router = APIRouter(
    tags=["Админка"],
    dependencies=[Depends(require_admin)],
    responses={401: {"description": "Токен не передан или не подошёл.", "model": ErrorResponse}},
)
log = get_logger(__name__)


@router.post("/payments/filter", response_model=PaymentsCollection, summary="Список платежей")
async def filter_payments(request: PaymentsFilterRequest, session: SessionDep):
    # Чтения идут через тот же transaction(), что и записи. Без него SQLAlchemy всё равно
    # откроет транзакцию неявно, но уже без statement_timeout: тяжёлый count(*) по
    # разросшемуся журналу займёт соединение из пула без ограничения по времени —
    # ровно та ситуация, от которой таймауты и заводились.
    async with transaction(session):
        page = await PaymentRepository(session).filter(
            page=request.pagination.page,
            limit=request.pagination.limit,
            id=request.id,
            payment_id=request.payment_id,
            user_id=request.user_id,
            status=request.status,
            created_at_from=request.created_at_from,
            created_at_to=request.created_at_to,
        )
    return PaymentsCollection.from_page(page)


@router.post("/subscriptions/filter", response_model=SubscriptionsCollection, summary="Список подписок")
async def filter_subscriptions(request: SubscriptionsFilterRequest, session: SessionDep):
    async with transaction(session):
        page = await SubscriptionRepository(session).filter(
            page=request.pagination.page,
            limit=request.pagination.limit,
            id=request.id,
            user_id=request.user_id,
            status=request.status,
            active=request.active,
        )
    return SubscriptionsCollection.from_page(page)


@router.post(
    "/webhook_events/filter",
    response_model=WebhookEventsCollection,
    summary="Журнал входящих уведомлений",
)
async def filter_webhook_events(request: WebhookEventsFilterRequest, session: SessionDep):
    async with transaction(session):
        page = await WebhookEventRepository(session).filter(
            page=request.pagination.page,
            limit=request.pagination.limit,
            id=request.id,
            event_key=request.event_key,
            status=request.status,
            signature_valid=request.signature_valid,
            has_errors=request.has_errors,
            created_at_from=request.created_at_from,
            created_at_to=request.created_at_to,
        )
    return WebhookEventsCollection.from_page(page)


@dataclass(frozen=True, slots=True)
class StoredEvent:
    """Событие журнала в том виде, в каком его читают за пределами транзакции.

    Наружу выносятся значения, а не ORM-модель: иначе читателю приходится помнить,
    что объект переживает свою транзакцию и в любой момент может пойти в базу.
    """

    payload: object
    signature_valid: bool | None
    payload_cleaned: bool
    status: str


def _refuse_reprocess_reason(event: StoredEvent, settings: Settings) -> str | None:
    """Почему это уведомление нельзя разбирать заново. None — можно.

    Граница безопасности проходит здесь же, а не только на входящем запросе. Иначе
    поддельное уведомление, отбитое с 401, остаётся лежать в журнале и ждёт, пока
    администратор нажмёт кнопку: подпись проверена, но обойдена на один клик позже.

    Отдельный случай — события, записанные при выключенной проверке: у них подпись
    не проверялась вовсе. Пока проверка выключена и сейчас, разбирать их можно, политика
    не менялась. Но если подпись уже требуется, старое непроверенное уведомление
    переигрывать нельзя — иначе включение проверки не закрывает ничего из накопленного.

    Третий случай тоньше двух первых: сохранённая копия тела отличается от присланной.
    Так выходит и когда Postgres не принял символ (нулевой байт, одинокий суррогат — тело
    кладётся очищенным, потому что сохранить испорченное уведомление важнее, чем сохранить
    дословно), и когда сохранять было нечего: тело больше предела, глубже предела или
    не разобралось вовсе — в журнал ушла заглушка. Разбирать такую копию заново значило бы
    провести платёж по данным, которых банк не присылал: под изменённым идентификатором
    или вовсе выдуманным. Настоящее уведомление получило бы потом «уже обрабатывали» —
    деньги списаны, доступа нет.

    Опирается он при этом на признак, записанный в момент приёма, а не на текст ошибки
    валидации. Разница принципиальная: ограничения длины в pydantic срабатывают раньше
    валидаторов, поэтому идентификатор, одновременно слишком длинный и с нулевым байтом,
    попадает в журнал с одной лишь ошибкой про длину. Искать в ней след починки бесполезно,
    и запрет пропустил бы ровно то, ради чего заведён. Факт правки известен в момент
    записи — его и храним.
    """
    if event.status == EventStatus.UNAUTHORIZED or event.signature_valid is False:
        return "Уведомление не прошло проверку подписи, переобработка запрещена"
    if event.signature_valid is None and settings.webhook_signature_enabled:
        return (
            "Уведомление записано, когда проверка подписи была выключена, "
            "и подтвердить его подлинность нечем. Переобработка запрещена"
        )
    if event.payload_cleaned:
        return (
            "Сохранённая копия тела отличается от присланной: в нём были символы, которых "
            "база не хранит, либо тело не удалось сохранить целиком — оно оказалось слишком "
            "большим, слишком глубоким или неразбираемым. Разбирать такую копию заново "
            "значило бы провести платёж по данным, которых банк не присылал. "
            "Переобработка запрещена"
        )
    return None


@router.post(
    "/webhook_events/{event_id}/reprocess",
    response_model=PaymentWebhookResponse,
    summary="Переобработать уведомление",
    responses={
        404: {"description": "События с таким идентификатором нет.", "model": ErrorResponse},
        409: {
            "description": "Разбирать это уведомление заново нельзя: не прошло проверку подписи, "
            "записано при выключенной проверке либо его тело сохранено не дословно.",
            "model": ErrorResponse,
        },
    },
    description=(
        "Разбирает сохранённое уведомление заново. Нужно, когда обработка не прошла "
        "по устранимой причине: например, пользователя не было в базе, а потом он появился. "
        "Просить банк прислать уведомление повторно не требуется, тело сохранено целиком.\n\n"
        "Если платёж уже проведён, повторный разбор упрётся в тот же уникальный индекс "
        "и вернёт duplicate, ничего не изменив.\n\n"
        "Уведомление, не прошедшее проверку подписи, переобработать нельзя: его тело "
        "не подтверждено банком, и разобрать его отсюда значило бы обойти проверку. "
        "Так же нельзя переобработать то, что записано при выключенной проверке, "
        "если сейчас подпись требуется."
    ),
)
async def reprocess_webhook_event(
    event_id: Annotated[int, Path(ge=1, le=MAX_INT8)],
    session: SessionDep,
    settings: SettingsDep,
):
    events = WebhookEventRepository(session)

    # Чтение обёрнуто в транзакцию явно: use case ниже открывает свою, а неявно начатая
    # транзакция от «голого» чтения ему помешала бы. Наружу из блока выносятся значения,
    # а не сам объект: иначе читателю приходится держать в голове, что ORM-модель
    # переживает свою транзакцию.
    async with transaction(session):
        event = await events.get(event_id)
        if event is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Событие не найдено")
        stored = StoredEvent(
            payload=event.raw_payload,
            signature_valid=event.signature_valid,
            payload_cleaned=event.payload_cleaned,
            status=event.status,
        )

    refusal = _refuse_reprocess_reason(stored, settings)
    if refusal is not None:
        log.warning("webhook_event.reprocess_refused", event_id=event_id, reason=refusal)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=refusal)

    response = await parse_and_process(session, settings, event_id=event_id, payload=stored.payload)
    log.info("webhook_event.reprocessed", event_id=event_id, result=response.status)
    return response
