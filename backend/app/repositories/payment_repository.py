from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import Page
from app.core.payment_status import CONFIRMED_STATUS
from app.models import Payment
from app.repositories.pagination import paginate


@dataclass(frozen=True, slots=True)
class StoredPayment:
    """Уже записанный платёж — ровно те поля, по которым сверяют повтор.

    Репозиторий отдаёт значения, а не готовые формулировки: решать, что считать
    расхождением и как его назвать, — дело доменного слоя.

    Статуса здесь нет намеренно. Строка появляется только для подтверждённого платежа
    (см. use case), поэтому у любого записанного платежа статус один и тот же, и поле
    было бы полем-константой: сверять по нему нечего, а проверка «а вдруг не CONFIRMED»
    выглядела бы как бизнес-правило, будучи тождественно истинной.
    """

    user_id: int
    amount: int


class PaymentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def insert_if_absent(self, *, payment_id: str, user_id: int, amount: int) -> int | None:
        """Вставить платёж, если такого ещё нет. Вернуть id новой строки либо None, если это повтор.

        Одним запросом вместо «сначала SELECT, потом INSERT». Разница принципиальная:
        проверка перед вставкой оставляет окно между чтением и записью, и два одновременных
        повтора одного уведомления оба увидят «платежа нет» и оба его создадут.
        Здесь решение принимает база на уникальном индексе, окна не существует.

        Пустой RETURNING означает, что строка уже была, то есть уведомление повторное.
        """
        stmt = (
            pg_insert(Payment)
            # Статус не параметр: строка появляется только для подтверждённого платежа
            # (см. use case), и передавать сюда всегда одно и то же значение значило бы
            # изображать выбор, которого нет. Тот же довод, что и в StoredPayment выше.
            .values(payment_id=payment_id, user_id=user_id, amount=amount, status=CONFIRMED_STATUS)
            .on_conflict_do_nothing(index_elements=[Payment.payment_id])
            .returning(Payment.id)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def stored(self, payment_id: str) -> StoredPayment | None:
        """Уже записанный платёж с этим идентификатором, если он есть.

        Один запрос на всё, что нужно знать о повторе: кому платёж принадлежит и совпадает
        ли содержимое. Повтор — самый частый сценарий на этой ручке, и разбивать его
        на несколько чтений одной и той же строки незачем.

        Владелец нужен отдельно от ``user_id`` из запроса: дату окончания подписки в ответе
        берут по нему. Иначе ответ превращается в справочник — перебирая чужие идентификаторы
        пользователей под одним известным ``payment_id``, посторонний читает и список
        существующих людей, и срок подписки каждого.
        """
        row = (
            await self.session.execute(
                sa.select(Payment.user_id, Payment.amount).where(Payment.payment_id == payment_id)
            )
        ).first()
        if row is None:
            return None
        return StoredPayment(user_id=row.user_id, amount=row.amount)

    async def filter(
        self,
        *,
        page: int = 1,
        limit: int = 20,
        id: int | None = None,
        payment_id: str | None = None,
        user_id: int | None = None,
        status: str | None = None,
        created_at_from: datetime | None = None,
        created_at_to: datetime | None = None,
    ) -> Page:
        stmt = sa.select(Payment)

        if id is not None:
            stmt = stmt.where(Payment.id == id)
        if payment_id:
            stmt = stmt.where(Payment.payment_id == payment_id)
        if user_id is not None:
            stmt = stmt.where(Payment.user_id == user_id)
        if status:
            stmt = stmt.where(Payment.status == status)
        if created_at_from:
            stmt = stmt.where(Payment.created_at >= created_at_from)
        if created_at_to:
            stmt = stmt.where(Payment.created_at <= created_at_to)

        stmt = stmt.order_by(Payment.created_at.desc(), Payment.id.desc())
        return await paginate(self.session, stmt, page=page, limit=limit)
