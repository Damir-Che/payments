from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Payment(Base):
    """Платёж, о котором сообщил банк.

    Запись неизменяемая: если позже придёт возврат, правильным решением будет добавить
    компенсирующую запись, а не переписать эту. Так в истории остаётся и оплата, и возврат.
    """

    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)

    # Идентификатор платежа на стороне банка. Уникальность на нём — единственная настоящая
    # защита от дубля при одновременных повторах уведомления.
    payment_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )

    # Сумма хранится ровно в том виде, в каком её прислал банк. Единицы измерения
    # не интерпретируются: в задании нет цены тарифа, а гадать про копейки вредно.
    amount: Mapped[int] = mapped_column(Integer, nullable=False)

    status: Mapped[str] = mapped_column(Text, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (Index("ix_payments_user_id_created_at", text("user_id"), text("created_at DESC")),)
