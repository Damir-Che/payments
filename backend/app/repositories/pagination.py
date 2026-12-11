"""Выборка страницы из базы: счётчик, срез и границы у обоих чисел.

Сама структура страницы объявлена в ядре — её читают и репозитории, и схемы ответов,
и знать друг о друге этим слоям незачем.
"""

from __future__ import annotations

from math import ceil

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.limits import DEFAULT_LIMIT, MAX_LIMIT, MAX_PAGE
from app.core.pagination import Page


async def paginate(session: AsyncSession, stmt: Select, *, page: int, limit: int) -> Page:
    # Границы и у страницы, и у размера: смещение считается как (page - 1) * limit,
    # и при бесконтрольном page оно переполняет bigint — ровно то, ради чего заведён
    # MAX_PAGE. Раньше зажимался только limit, а комментарий ниже обещал оба.
    page = min(max(1, int(page or 1)), MAX_PAGE)
    # Границы приводятся здесь, потому что репозиторий вызывают не только из API: сюда
    # приходят и тесты, и обслуживающие скрипты, где схемы с её 422 нет вовсе. Запросу
    # из панели этот код не нужен — там limit больше MAX_LIMIT отбивается валидацией,
    # и отбивается честной ошибкой, а не молчаливым обрезанием.
    limit = min(max(1, int(limit or DEFAULT_LIMIT)), MAX_LIMIT)

    total = (
        await session.execute(select(func.count()).select_from(stmt.order_by(None).subquery()))
    ).scalar_one()

    rows = (await session.execute(stmt.limit(limit).offset((page - 1) * limit))).scalars().all()

    return Page(
        collection=list(rows),
        page=page,
        # ceil(0 / limit) и так ноль — отдельная ветка ничего не меняла.
        pages=ceil(total / limit),
        items=total,
        limit=limit,
    )
