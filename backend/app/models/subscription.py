from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SubscriptionStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"


class Subscription(Base):
    """Подписка пользователя.

    На user_id стоит уникальность. Она нужна не только логически («одна подписка на человека»),
    но и технически: без неё нельзя сделать ``INSERT ... ON CONFLICT (user_id) DO UPDATE``,
    то есть продлить подписку одним атомарным запросом, без чтения перед записью.

    Источник истины по доступу — expires_at: истёкшая подписка остаётся в статусе 'active',
    и отдельная фоновая переброска в 'expired' не нужна, запросы всё равно сверяются с датой.

    Статус при этом не декоративный. 'expired' — единственный способ отозвать доступ,
    который даёт схема: его ставит человек при возврате, чарджбэке или бане. Продление
    такую подписку не воскрешает вместе с её днями, а отсчитывает срок заново от текущего
    момента (см. SubscriptionRepository.activate_or_extend).
    """

    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint(
            f"status IN ('{SubscriptionStatus.ACTIVE}', '{SubscriptionStatus.EXPIRED}')",
            name="ck_subscriptions_status",
        ),
        Index(
            "ix_subscriptions_active_expires_at",
            text("expires_at"),
            postgresql_where=text(f"status = '{SubscriptionStatus.ACTIVE}'"),
        ),
    )
