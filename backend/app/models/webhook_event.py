from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class EventStatus(StrEnum):
    """Что стало с записью в журнале входящих уведомлений.

    Это внутреннее состояние журнала, а не ответ банку: в ответ уходит
    ``ResultCode``. Словари похожи, но живут отдельно намеренно. Например, отказ
    из-за неизвестного пользователя банк видит как ``rejected``, а в журнале он
    лежит как ``failed`` — рядом с битым payload, потому что руками разбирают
    оба случая одинаково.
    """

    RECEIVED = "received"  # принято, обработка ещё не завершилась
    PROCESSED = "processed"  # новый подтверждённый платёж, подписка продлена
    DUPLICATE = "duplicate"  # такой payment_id уже обрабатывали
    IGNORED = "ignored"  # статус не CONFIRMED, по договорённости ничего не делаем
    FAILED = "failed"  # разобрать не удалось: битый payload или нет такого пользователя
    UNAUTHORIZED = "unauthorized"  # подпись не сошлась


class WebhookEvent(Base):
    """Журнал входящих уведомлений.

    Таблицы нет в задании, она добавлена осознанно. Уведомление сохраняется целиком до того,
    как мы начнём его разбирать, поэтому при любом разборе полётов видно, что именно прислал
    банк, а не то, как мы это поняли. Это же даёт возможность переобработать событие, не прося
    банк прислать его заново.
    """

    __tablename__ = "webhook_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    # payment_id из тела запроса, если тело вообще удалось разобрать.
    event_key: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Аннотация Any, а не dict: банк вправе прислать массив, строку или число, и тело,
    # которое не удалось разобрать, ложится сюда строкой целиком. Обещать здесь dict
    # значило бы соврать читателю — ровно как с status ниже.
    raw_payload: Mapped[Any] = mapped_column(JSONB, nullable=False)
    headers: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    request_ip: Mapped[str | None] = mapped_column(INET, nullable=True)

    # Тело пришлось починить, чтобы Postgres его принял: нулевой байт и одиночный суррогат
    # не хранятся ни в jsonb, ни в text. Значит, сохранённая копия от присланной отличается,
    # и разбирать её заново нельзя — платёж прошёл бы под изменённым идентификатором.
    #
    # Признак записи, а не ошибка разбора, поэтому колонка, а не элемент data_errors:
    # тот переписывается целиком на каждой отметке об исходе, а этот факт неизменен.
    payload_cleaned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    # Чем ответили банку. Хранится, а не выводится из статуса: статус ответа и статус записи
    # намеренно разные словари, а дату окончания подписки из журнала не восстановить вовсе.
    #
    # NULL — «ответа ещё нет»: строка заводится до разбора. Это состояние отличается
    # от пустого ответа и означает, что разбор не дошёл до конца.
    response_body: Mapped[Any | None] = mapped_column(JSONB, nullable=True)

    # Три состояния, а не два. NULL означает «проверка не проводилась» — подпись выключена
    # в настройках. Писать сюда true значило бы утверждать в журнале факт, которого не было,
    # а на этом же поле висит запрет переобрабатывать неподписанное.
    signature_valid: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # Аннотация именно str, а не EventStatus: пишем мы всегда член перечисления, но обратно
    # из базы приходит обычная строка. Обещать здесь EventStatus значило бы соврать читателю.
    status: Mapped[str] = mapped_column(Text, nullable=False)
    data_errors: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")

    # Ссылка на созданный платёж, если он был создан. Отдельное имя, чтобы не путать
    # с event_key: там строковый идентификатор банка, здесь наш внутренний id строки.
    linked_payment_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("payments.id", ondelete="SET NULL"), nullable=True
    )

    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('" + "', '".join(EventStatus) + "')",
            name="ck_webhook_events_status",
        ),
        Index("ix_webhook_events_created_at", text("created_at DESC")),
        Index("ix_webhook_events_status_created_at", text("status"), text("created_at DESC")),
        Index("ix_webhook_events_event_key", "event_key"),
    )
