from datetime import date

from sqlalchemy import BigInteger, Date, ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class MeetingsAttendance(Base):
    """Посещения встреч.

    В задании сказано «считай, что такая таблица есть». Она заведена по-настоящему, чтобы
    query.sql можно было выполнить, а не только прочитать глазами: под него есть тест
    на подготовленных данных.
    """

    __tablename__ = "meetings_attendance"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[date] = mapped_column(Date, nullable=False)

    __table_args__ = (Index("ix_meetings_attendance_user_id_date", text("user_id"), text("date DESC")),)
