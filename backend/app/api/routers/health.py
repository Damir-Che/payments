from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import SessionDep
from app.core.db import transaction

router = APIRouter(tags=["Служебное"])


class Health(BaseModel):
    """Ответ проверок. Объявлен моделью, как и все остальные ответы: голый dict
    не попадает в схему API, и /docs про эти ручки не рассказывает ничего."""

    status: str
    database: str | None = None


@router.get("/health", summary="Проверка живости", response_model=Health)
async def health() -> Health:
    return Health(status="ok")


@router.get("/health/ready", summary="Готовность принимать трафик", response_model=Health)
async def readiness(session: SessionDep) -> Health:
    """Проверяет, что база отвечает. Используется в HEALTHCHECK контейнера и в docker-compose,
    чтобы приложение не начало принимать вебхуки раньше, чем поднимется Postgres.

    Через transaction() — чтобы у проверки готовности был тот же statement_timeout.
    Проверка живости, которая сама умеет висеть бесконечно, бесполезна.
    """
    async with transaction(session):
        await session.execute(text("SELECT 1"))
    return Health(status="ok", database="ok")
