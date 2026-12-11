"""Схемы админ-API.

Списки везде отдаются в одном виде: ``{"collection": [...], "pagination": {...}}``.
Единообразие сделано ради фронта: на такой формат пишется один универсальный провайдер данных,
а не отдельный разбор ответа под каждый раздел.

Фильтры описаны явными полями, а не свободным словарём. Так они попадают в Swagger,
и видно, по чему вообще можно искать.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.limits import DEFAULT_LIMIT, MAX_INT8, MAX_LIMIT, MAX_PAGE
from app.core.pagination import Page
from app.schemas.webhook import StorableText


class PaginationRequest(BaseModel):
    page: int = Field(default=1, ge=1, le=MAX_PAGE)
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)


class PaginationState(BaseModel):
    page: int
    pages: int
    items: int
    limit: int


class BaseFilterRequest(BaseModel):
    # Неизвестное поле — это отказ, а не «отдай всё». Опечатка в имени фильтра
    # (user_idd, created_from) молча превращалась в запрос без условий, и выдача,
    # в которой ничего не отфильтровано, выглядела как честный ответ. Раз фильтры
    # объявлены явными полями, чтобы было видно, по чему можно искать, — молчать
    # об остальном противоречит самому решению.
    model_config = ConfigDict(extra="forbid")

    pagination: PaginationRequest = Field(default_factory=PaginationRequest)


RowId = Annotated[int, Field(ge=1, le=MAX_INT8)]
UserId = Annotated[int, Field(ge=1, le=MAX_INT8)]

# Текст фильтра уходит параметром в сравнение по text-колонке, и Postgres отказывается
# сравнивать то, чего не может быть в строке: нулевой байт, одинокий суррогат. Отказ
# прилетает уже из драйвера, то есть админка получает 500 на запрос, который должен был
# вернуть пустую выборку. Ровно эта защита стояла на вебхуке — и только на нём: значение
# приходит снаружи в обоих случаях, а прикрыт был один вход из двух.
SearchText = Annotated[StorableText, Field(max_length=255)]
StatusText = Annotated[StorableText, Field(max_length=64)]


class PaymentsFilterRequest(BaseFilterRequest):
    id: RowId | None = None
    payment_id: SearchText | None = None
    user_id: UserId | None = None
    status: StatusText | None = None
    created_at_from: datetime | None = None
    created_at_to: datetime | None = None


class SubscriptionsFilterRequest(BaseFilterRequest):
    id: RowId | None = None
    user_id: UserId | None = None
    status: StatusText | None = None
    active: bool | None = Field(
        default=None,
        description="true — подписка действует прямо сейчас (status=active и срок не вышел).",
    )


class WebhookEventsFilterRequest(BaseFilterRequest):
    id: RowId | None = None
    event_key: SearchText | None = Field(default=None, description="payment_id из тела уведомления.")
    status: StatusText | None = None
    signature_valid: bool | None = None
    has_errors: bool | None = Field(
        default=None,
        description="true — только события с непустым data_errors. По этому полю "
        "разбирают расхождения и подмены, и найти их иначе можно было только глазами.",
    )
    created_at_from: datetime | None = None
    created_at_to: datetime | None = None


class PaymentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    payment_id: str
    user_id: int
    amount: int
    status: str
    created_at: datetime


class SubscriptionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    status: str
    expires_at: datetime


class WebhookEventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_key: str | None
    raw_payload: Any
    headers: dict
    request_ip: str | None
    signature_valid: bool | None
    # Сохранённая копия отличается от присланной: в теле были символы, которых Postgres
    # не хранит. Отдаётся наружу, потому что от этого признака зависит запрет
    # переобрабатывать событие, и панель должна объяснять отказ до нажатия, а не после.
    payload_cleaned: bool
    # Чем ответили банку. null — до ответа дело не дошло: событие записано, а разбор
    # оборвался. Отличать это от пустого ответа обязательно, поэтому поле необязательное,
    # а не подставляет пустой объект.
    response_body: Any | None
    status: str
    data_errors: list[str]
    linked_payment_id: int | None
    processed_at: datetime | None
    created_at: datetime

    @field_validator("request_ip", mode="before")
    @classmethod
    def ip_to_string(cls, value: object) -> str | None:
        """Драйвер возвращает колонку inet объектом IPv4Address/IPv6Address.

        Наружу отдаём строку: клиентам админки удобнее получать готовое значение,
        чем разбирать сериализацию адреса.
        """
        return None if value is None else str(value)


class Collection[ViewT: BaseModel](BaseModel):
    """Страница списка в том виде, в каком её ждёт админ-панель.

    Форма объявлена один раз на все три списка, поэтому ``response_model`` в роутере
    описывает ровно то, что действительно возвращается.
    """

    collection: list[ViewT]
    pagination: PaginationState

    @classmethod
    def from_page(cls, page: Page) -> Self:
        # Строки из репозитория приходят объектами SQLAlchemy: их разбирают вложенные
        # view-модели, у которых включён from_attributes.
        return cls.model_validate(
            {
                "collection": page.collection,
                "pagination": {
                    "page": page.page,
                    "pages": page.pages,
                    "items": page.items,
                    "limit": page.limit,
                },
            }
        )


class PaymentsCollection(Collection[PaymentView]):
    pass


class SubscriptionsCollection(Collection[SubscriptionView]):
    pass


class WebhookEventsCollection(Collection[WebhookEventView]):
    pass
