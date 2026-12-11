from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import INTERVAL
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limits import MAX_EXPIRES_AT
from app.core.pagination import Page
from app.models import Subscription, SubscriptionStatus
from app.repositories.pagination import paginate


@dataclass(frozen=True, slots=True)
class Extension:
    """Результат продления: до какого числа открыт доступ и что было с подпиской до этого.

    ``revoked_before`` нужен не для арифметики — она вся в SQL, — а для журнала: отзыв
    доступа, снятый очередным платежом, обязан быть заметен человеку.
    """

    expires_at: datetime
    revoked_before: bool


@dataclass(frozen=True, slots=True)
class CurrentAccess:
    """Состояние доступа на момент ответа.

    Дата отдельно от признака отзыва: доступ, погашенный человеком, может иметь срок
    далеко в будущем, и одна лишь дата описывала бы его как действующий.
    """

    expires_at: datetime
    revoked: bool


def capped(expires_at: sa.ColumnElement) -> sa.ColumnElement:
    """Ограничить дату окончания сверху, чтобы её всегда можно было прочитать обратно.

    Накопление продлений ничем не ограничено, и достаточно длинная череда платежей уводит
    expires_at за 9999 год. Postgres такую дату хранит молча — его предел на порядки дальше, —
    а вот драйвер уже не может превратить её в datetime, потому что в Python года 10000 нет.

    Ломается при этом не запись, а чтение, и потому не там, где ошиблись: список подписок
    в админке отсортирован по убыванию даты, поэтому одна такая строка встаёт первой
    и роняет весь раздел. Через вебхук это выглядит ещё хуже: RETURNING не декодируется,
    ответ становится 500, а 500 для банка означает «повтори» — и он повторяет бесконечно.

    Потолок делает переполнение невозможным: дальше подписка просто перестаёт расти,
    оставаясь действующей до даты, которую ни один живой человек не увидит.
    """
    return sa.func.least(expires_at, sa.literal(MAX_EXPIRES_AT, sa.DateTime(timezone=True)))


class SubscriptionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def activate_or_extend(self, *, user_id: int, period_days: int) -> Extension:
        """Активировать подписку или продлить существующую. Вернуть новую дату окончания.

        Вся арифметика вынесена в SQL, приложение не читает текущее значение перед записью.
        Это закрывает потерянное обновление: два разных платежа одного пользователя, пришедшие
        одновременно, дадут ровно два периода, а не один.

        GREATEST(expires_at, now()) — отступление от буквы задания, согласованное отдельно.
        В условии написано просто «expires_at = +30 дней». Я спросил, накапливать оплату
        или отсчитывать от текущего момента, предложил накопление и получил подтверждение.
        Поэтому: подписка ещё действует — оплаченные дни не сгорают, период прибавляется
        к дате окончания; истекла — отсчёт идёт от текущего момента.

        Если бы подтверждения не было, это осталось бы допущением, и записывать его
        следовало бы как допущение, а не как требование.

        Отозванная подписка (status='expired') не воскресает вместе со своими днями:
        для неё отсчёт всегда идёт от текущего момента. Иначе отзыв доступа отменялся бы
        следующим платежом, возвращая и все снятые дни: погасили подписку с датой на год
        вперёд, человек доплатил тридцать дней — и получил год и месяц.

        now() в Postgres — время начала транзакции, поэтому внутри одной транзакции значение
        стабильно и не зависит от того, сколько выполнялись предыдущие запросы.
        """
        # Единственное чтение перед записью — и оно не для арифметики, а для журнала:
        # платёж, снимающий отзыв доступа, обязан оставить след. Под замок берётся ровно
        # та строка, которую следующий запрос всё равно обновит, поэтому нового порядка
        # блокировок не появляется, а к моменту upsert'а её никто не переведёт в другой
        # статус. Строки может не быть — тогда отзыва не было по определению.
        revoked_before = (
            await self.session.execute(
                sa.select(Subscription.status).where(Subscription.user_id == user_id).with_for_update()
            )
        ).scalar_one_or_none() == SubscriptionStatus.EXPIRED

        # Значение уходит связанным параметром, а не подставляется в текст запроса,
        # поэтому int() здесь не про инъекцию: он гарантирует, что строка интервала
        # соберётся из числа, а не из чего попало.
        period = sa.cast(sa.literal(f"{int(period_days)} days"), INTERVAL)

        starts_from = sa.case(
            (Subscription.status == SubscriptionStatus.EXPIRED, sa.func.now()),
            # Subscription.expires_at здесь — значение уже лежащей в таблице строки.
            else_=sa.func.greatest(Subscription.expires_at, sa.func.now()),
        )

        stmt = (
            pg_insert(Subscription)
            .values(
                user_id=user_id,
                status=SubscriptionStatus.ACTIVE,
                expires_at=capped(sa.func.now() + period),
            )
            .on_conflict_do_update(
                index_elements=[Subscription.user_id],
                set_={
                    "status": SubscriptionStatus.ACTIVE,
                    "expires_at": capped(starts_from + period),
                },
            )
            .returning(Subscription.expires_at)
        )
        expires_at = (await self.session.execute(stmt)).scalar_one()
        return Extension(expires_at=expires_at, revoked_before=revoked_before)

    async def current_access(self, user_id: int) -> CurrentAccess | None:
        """Что сейчас с доступом пользователя. None — подписки нет вовсе.

        Нужно, чтобы на повторное уведомление ответить осмысленно, а не пустотой.
        Возвращается текущее состояние, а не снимок первого ответа: спрашивают «до какого
        числа открыт доступ». Три одинаковых уведомления подряд дадут одно и то же число,
        но прошедший между ними другой платёж его сдвинет.

        Статус читается вместе с датой намеренно. «Подписка действует» в этом проекте
        означает `status='active'` и срок в будущем — так считает и query.sql, и фильтр
        в админке. По одной дате выходило третье, расходящееся определение: отозванный
        вручную доступ со сроком на год вперёд ответ описывал как открытый до этой даты,
        то есть API сообщал банку прямо противоположное тому, что решил человек.
        """
        row = (
            await self.session.execute(
                sa.select(Subscription.expires_at, Subscription.status).where(Subscription.user_id == user_id)
            )
        ).first()
        if row is None:
            return None
        return CurrentAccess(expires_at=row.expires_at, revoked=row.status == SubscriptionStatus.EXPIRED)

    async def filter(
        self,
        *,
        page: int = 1,
        limit: int = 20,
        id: int | None = None,
        user_id: int | None = None,
        status: str | None = None,
        active: bool | None = None,
    ) -> Page:
        stmt = sa.select(Subscription)

        if id is not None:
            stmt = stmt.where(Subscription.id == id)
        if user_id is not None:
            stmt = stmt.where(Subscription.user_id == user_id)
        if status:
            stmt = stmt.where(Subscription.status == status)
        if active is not None:
            # «Действует» определяется по дате окончания, а не только по полю status:
            # запись остаётся в статусе active и после того, как срок вышел.
            condition = sa.and_(
                Subscription.status == SubscriptionStatus.ACTIVE,
                Subscription.expires_at > sa.func.now(),
            )
            stmt = stmt.where(condition if active else sa.not_(condition))

        stmt = stmt.order_by(Subscription.expires_at.desc(), Subscription.id.desc())
        return await paginate(self.session, stmt, page=page, limit=limit)
