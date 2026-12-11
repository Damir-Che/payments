from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import Page
from app.models import EventStatus, WebhookEvent
from app.repositories.pagination import paginate


class WebhookEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        # Any, а не dict | list | str: банк вправе прислать число или true, и они доходят
        # сюда как есть. Перечислять типы, забыв половину, хуже, чем не перечислять вовсе.
        raw_payload: Any,
        headers: dict,
        request_ip: str | None,
        signature_valid: bool | None,
        payload_cleaned: bool = False,
        event_key: str | None = None,
        status: EventStatus = EventStatus.RECEIVED,
        data_errors: list[str] | None = None,
        response_body: dict | None = None,
    ) -> WebhookEvent:
        event = WebhookEvent(
            event_key=event_key,
            raw_payload=raw_payload,
            headers=headers,
            request_ip=request_ip,
            signature_valid=signature_valid,
            payload_cleaned=payload_cleaned,
            status=status,
            data_errors=data_errors or [],
            response_body=response_body,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def mark(
        self,
        event_id: int,
        *,
        status: EventStatus,
        data_errors: list[str] | None = None,
        linked_payment_id: int | None = None,
        event_key: str | None = None,
        response_body: dict | None = None,
    ) -> bool:
        """Отметить исход. Вернуть False, если запись осталась нетронутой.

        Возвращаемое значение не декоративное: отметка может не выполниться, и без него
        вызывающий код не отличил бы «записали» от «отказались записывать».
        """
        values: dict = {"status": status, "processed_at": sa.func.now()}
        if data_errors is not None:
            values["data_errors"] = data_errors
        if linked_payment_id is not None:
            values["linked_payment_id"] = linked_payment_id
        if event_key is not None:
            values["event_key"] = event_key
        if response_body is not None:
            values["response_body"] = response_body

        result = await self.session.execute(
            sa.update(WebhookEvent)
            .where(
                WebhookEvent.id == event_id,
                # processed — состояние окончательное. Переобработка того же события
                # вернёт duplicate, и без этой оговорки строка, которая на самом деле
                # создала платёж, начала бы утверждать, что была повтором, а processed_at
                # съехало бы на время нажатия кнопки. Журнал существует ради истории,
                # переписывать её он не должен.
                WebhookEvent.status != EventStatus.PROCESSED,
            )
            .values(**values)
        )
        return result.rowcount > 0

    async def get(self, event_id: int) -> WebhookEvent | None:
        return await self.session.get(WebhookEvent, event_id)

    async def filter(
        self,
        *,
        page: int = 1,
        limit: int = 20,
        id: int | None = None,
        event_key: str | None = None,
        status: str | None = None,
        signature_valid: bool | None = None,
        has_errors: bool | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
    ) -> Page:
        stmt = sa.select(WebhookEvent)

        if id is not None:
            stmt = stmt.where(WebhookEvent.id == id)
        if event_key:
            stmt = stmt.where(WebhookEvent.event_key == event_key)
        if status:
            stmt = stmt.where(WebhookEvent.status == status)
        if signature_valid is not None:
            stmt = stmt.where(WebhookEvent.signature_valid.is_(signature_valid))
        if has_errors is not None:
            # Расхождения и подмены живут в data_errors у событий, которые сами по себе
            # выглядят благополучно: duplicate, ignored, processed. Без этого фильтра
            # найти их можно было только пролистав весь журнал глазами.
            written = sa.func.coalesce(sa.func.array_length(WebhookEvent.data_errors, 1), 0) > 0
            stmt = stmt.where(written if has_errors else sa.not_(written))
        if created_at_from:
            stmt = stmt.where(WebhookEvent.created_at >= created_at_from)
        if created_at_to:
            stmt = stmt.where(WebhookEvent.created_at <= created_at_to)

        stmt = stmt.order_by(WebhookEvent.created_at.desc(), WebhookEvent.id.desc())
        return await paginate(self.session, stmt, page=page, limit=limit)
