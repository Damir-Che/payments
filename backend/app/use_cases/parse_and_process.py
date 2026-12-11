"""Разбор сохранённого тела и обработка платежа.

Уведомление попадает сюда из двух мест: живого вебхука и кнопки «Переобработать»
в админке. Шаги у них одни и те же — провалидировать тело, на неудаче пометить событие
и ответить отказом, на удаче отдать в доменный слой, — и обе точки обязаны отвечать
одинаково. Пока эти четыре шага стояли в двух местах, «одинаково» держалось на том,
что их никто не правил по отдельности.
"""

from __future__ import annotations

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import transaction
from app.core.logging import get_logger
from app.models import EventStatus
from app.repositories import WebhookEventRepository
from app.schemas.webhook import (
    PaymentWebhookRequest,
    PaymentWebhookResponse,
    describe_validation_errors,
)
from app.use_cases.process_payment_webhook import ProcessPaymentWebhook

log = get_logger(__name__)


async def parse_and_process(
    session: AsyncSession,
    settings: Settings,
    *,
    event_id: int,
    payload: object,
) -> PaymentWebhookResponse:
    """Разобрать тело уже записанного события и довести платёж до конца."""
    try:
        request = PaymentWebhookRequest.model_validate(payload)
    except ValidationError as exc:
        return await refuse(session, event_id, describe_validation_errors(exc))

    use_case = ProcessPaymentWebhook(session, period_days=settings.subscription_period_days)
    outcome = await use_case.call(event_id=event_id, request=request)
    return PaymentWebhookResponse.from_outcome(outcome, event_id=event_id)


async def refuse(session: AsyncSession, event_id: int, errors: list[str]) -> PaymentWebhookResponse:
    """Отказ отдаётся с кодом 200: уведомление мы приняли и сохранили.

    Повторять его банку бессмысленно, ретрай осмыслен только на 5xx.
    """
    # Ответ собирается до записи и возвращается ровно тот же объект, что лёг в журнал.
    # Собрать его дважды означало бы позволить копиям разойтись на первой же правке.
    response = PaymentWebhookResponse.rejected(errors, event_id=event_id)
    async with transaction(session):
        written = await WebhookEventRepository(session).mark(
            event_id,
            status=EventStatus.FAILED,
            data_errors=errors,
            response_body=response.model_dump(mode="json"),
        )
    if written:
        log.warning("webhook.rejected", event_id=event_id, errors=errors)
    else:
        # Событие уже помечено processed, и переписывать историю журнал не станет.
        # Тогда отметка нигде не сохраняется, и промолчать здесь значило бы потерять
        # отказ целиком — ровно так же, как в доменном слое.
        log.warning("webhook.rejected_but_journal_kept_as_is", event_id=event_id, errors=errors)
    return response
