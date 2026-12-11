from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def exists(self, user_id: int) -> bool:
        """Есть ли такой пользователь.

        Внешний ключ на payments.user_id всё равно не даст записать платёж на несуществующего
        пользователя, но явная проверка нужна: она даёт понятную причину отказа и не роняет
        транзакцию нарушением ограничения.
        """
        stmt = select(User.id).where(User.id == user_id).limit(1)
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None
