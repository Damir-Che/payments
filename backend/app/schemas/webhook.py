"""Схемы вебхука.

Модели описаны подробно намеренно: из них строится страница /docs, а она в этом проекте
играет роль живой документации. Открыв её, можно отправить уведомление прямо из браузера
и увидеть, что второй и третий раз ответ приходит со статусом duplicate.
"""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Annotated, Literal

from fastapi.exceptions import RequestValidationError
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from app.core.limits import MAX_INT4, MAX_INT8
from app.core.payment_status import CONFIRMED_STATUS
from app.core.result import ResultCode, WebhookOutcome
from app.core.text import UNSTORABLE_TEXT_REASON, canonical_key, is_storable

# Символы, которых в идентификаторе быть не должно: управляющие (Cc), форматирующие
# вроде нулевой ширины (Cf), разделители строк и абзацев (Zl, Zp).
#
# Обычного пробела здесь нет намеренно. Он видим, ни за что себя не выдаёт и подменить
# им ничего нельзя, а запрет означал бы вечный отказ: идентификатор с пробелом внутри
# не станет валидным никогда, банк повторит его в том же виде, и платёж потеряется.
# Остальные пробельные символы (Zs) — как раз маскирующиеся, и они запрещены.
INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
ORDINARY_SPACE = " "
INVISIBLE_IN_KEY_REASON = "идентификатор содержит непечатаемые символы"


def _reject_unstorable(value: object) -> object:
    """Отбить строку, которую Postgres не примет в text-колонку.

    Такие значения чинить за банк нельзя. В журнал испорченное тело кладётся очищенным —
    там важно сохранить хоть что-то, — но payment_id это ключ идемпотентности: подменив
    в нём символ, мы объявили бы два разных платежа банка одним. Второй получил бы ответ
    «уже обрабатывали», деньги списаны, доступа нет. Поэтому здесь честный отказ.

    Проверка стоит **до** ограничений длины, а не после, и это не вкусовщина: после них
    она на слишком длинном значении не выполнялась бы вовсе, и отказ называл бы длину,
    умалчивая про символ, который база не примет. Причина отказа обязана быть настоящей —
    по ней оператор решает, что делать с уведомлением, а сам факт починки тела определяет,
    можно ли будет разобрать его заново.

    Нестроковое значение пропускается дальше нетронутым: сообщить «это не строка» —
    работа самого pydantic, и делать её вторым голосом незачем.
    """
    if isinstance(value, str) and not is_storable(value):
        raise ValueError(UNSTORABLE_TEXT_REASON)
    return value


def _forbidden_in_key(char: str) -> bool:
    category = unicodedata.category(char)
    return category in INVISIBLE_CATEGORIES or (category == "Zs" and char != ORDINARY_SPACE)


def _normalize_key(value: str) -> str:
    """Привести ключ идемпотентности к единственному написанию.

    Сравнение идёт побайтово, поэтому «abc-123» и «abc-123 » — для базы разные платежи,
    два уникальных индекса и два продления подписки за одну оплату. Пробел по краям может
    добавить и прокси, и рука человека, а стоит это тридцать дней доступа.

    Края обрезаются: банк не выдаёт два идентификатора, отличающихся только пробелом
    снаружи, поэтому склеить два разных платежа обрезка не может.

    Дальше строка приводится к нормальной форме NFC. Причина та же, что и с пробелом,
    только заметить её труднее: «café-1» существует в двух написаниях — с готовой буквой
    é и с обычной e плюс отдельный знак ударения. На экране они неразличимы, а в базе это
    разные байты, то есть два платежа и два продления за одну оплату. Приведением
    идентификатора это не является: канонически эквивалентные строки — по определению
    Unicode одна и та же строка, записанная двумя способами, ровно как «пробел по краям»
    не меняет того, что внутри.

    А вот непечатаемый символ внутри строки — уже не форматирование: «abc-123» с нулевой
    шириной посередине выглядит как «abc-123», притворяется им и получает собственный
    платёж. Вырезать такое нельзя (это изменило бы идентификатор), поэтому отказ.
    """
    trimmed = canonical_key(value)
    if not trimmed:
        raise ValueError("идентификатор состоит из пробелов")
    if any(_forbidden_in_key(char) for char in trimmed):
        raise ValueError(INVISIBLE_IN_KEY_REASON)
    return trimmed


def _normalize_status(value: str) -> str:
    """Привести статус к единственному написанию.

    Статус — это слово из словаря, а не идентификатор, поэтому регистр и пробелы по краям
    для него ничего не значат. Сравнение же было точным, и «confirmed» строчными уходило
    в «действий не требуется» с кодом 200: банк не повторит, в журнале ни одной ошибки,
    об оплате мы узнаём от пользователя. Опечатка в регистре на стороне банка стоила бы
    ста процентов платежей.

    Из одних пробелов статуса не бывает. Без явной проверки такое значение проходило
    ограничение min_length, после обрезки краёв становилось пустым и уходило в журнал
    отметкой «unknown_status: » — сообщением, по которому нельзя понять вообще ничего.
    """
    normalized = value.strip().upper()
    if not normalized:
        raise ValueError("статус состоит из пробелов")
    return normalized


def _reject_bool(value: object) -> object:
    """Отбить true/false там, где ждём число.

    В Python bool — подкласс int, и pydantic честно приводит True к единице. Для денег
    это плохо кончается: уведомление с ``"user_id": true`` тихо зачисляется пользователю
    №1 и продлевает подписку ему. Молча переписать присланное нельзя — тот же принцип,
    по которому отбивается изменённый payment_id.
    """
    if isinstance(value, bool):
        raise ValueError("ожидается число, а не true или false")
    return value


StorableText = Annotated[str, BeforeValidator(_reject_unstorable)]
NumberOnly = Annotated[int, BeforeValidator(_reject_bool)]
IdempotencyKey = Annotated[str, BeforeValidator(_reject_unstorable), AfterValidator(_normalize_key)]
PaymentStatus = Annotated[str, BeforeValidator(_reject_unstorable), AfterValidator(_normalize_status)]


# Причины отказа по-русски. Ключ — машинный тип ошибки pydantic, а не её текст: тип
# стабилен между версиями, а формулировка меняется. Перевод живёт здесь, а не в админке,
# потому что один и тот же текст уходит и в ответ, и в журнал, и разъезжаться им нельзя.
VALIDATION_REASONS: dict[str, str] = {
    "missing": "поле обязательно",
    "int_parsing": "ожидается целое число",
    "int_type": "ожидается целое число",
    "int_from_float": "ожидается целое число, а не дробное",
    "string_type": "ожидается строка",
    "bool_parsing": "ожидается true или false",
    "model_type": "ожидается объект JSON с полями уведомления",
    "dict_type": "ожидается объект JSON с полями уведомления",
    "json_invalid": "тело не разбирается как JSON",
    "model_attributes_type": "ожидается объект JSON с полями уведомления",
    "datetime_type": "ожидается дата и время",
    "datetime_parsing": "дата и время не разбираются",
    "datetime_from_date_parsing": "дата не разбирается",
    "extra_forbidden": "неизвестное поле, такого фильтра нет",
}


def _describe(error: dict) -> str:
    """Одна ошибка разбора человеческим языком.

    ``value_error`` — это наши собственные проверки, и они уже написаны по-русски:
    pydantic лишь дописывает к ним свой префикс, который читателю ничего не даёт.

    Ограничения длины и диапазона собираются из контекста, поэтому в отказе видно
    не только «слишком длинно», но и насколько именно.
    """
    kind = error.get("type", "")
    context = error.get("ctx") or {}

    if kind == "value_error":
        return str(error["msg"]).removeprefix("Value error, ")
    if kind in ("string_too_long", "too_long"):
        return f"длиннее {context.get('max_length', 'допустимого')} символов"
    if kind in ("string_too_short", "too_short"):
        minimum = context.get("min_length")
        # Предел в один символ — единственный, который этой фразой не описать: «короче
        # 1 символов» и не по-русски, и не называет настоящую причину. А случай самый
        # частый из всех: пустая строка в обязательном поле.
        if minimum == 1:
            return "значение пустое"
        return f"короче {minimum or 'допустимого'} символов"
    if kind == "greater_than":
        return f"должно быть больше {context.get('gt')}"
    if kind == "greater_than_equal":
        return f"должно быть не меньше {context.get('ge')}"
    if kind == "less_than_equal":
        return f"должно быть не больше {context.get('le')}"
    if kind == "less_than":
        return f"должно быть меньше {context.get('lt')}"

    # Незнакомый тип отдаётся как есть: соврать про причину хуже, чем не перевести её.
    return VALIDATION_REASONS.get(kind, str(error["msg"]))


def describe_validation_errors(exc: ValidationError | RequestValidationError) -> list[str]:
    """Ошибки разбора тела в виде «поле: что не так».

    Принимает оба вида: pydantic бросает ``ValidationError`` при ручном разборе тела,
    FastAPI — ``RequestValidationError`` на своих ручках, и одно не наследуется от другого.
    Общее у них — метод ``errors()``, по которому здесь всё и делается.

    Один и тот же текст уходит и в ответ, и в журнал уведомлений, поэтому формулируется
    он в одном месте: иначе в админке и в ответе банку со временем оказываются разные
    описания одной и той же проблемы. Имя поля идёт первым и не переводится — по нему
    ищут в журнале, и оно должно совпадать с тем, что прислал банк.
    """
    messages = []
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"]) or "body"
        messages.append(f"{field}: {_describe(error)}")
    return messages


class PaymentWebhookRequest(BaseModel):
    """Уведомление банка об изменении статуса платежа."""

    # Длина проверяется по присланному значению, а не по нормализованному, и это
    # не оплошность: тот же предел стоит на event_key в журнале, а туда ключ попадает
    # до всякой обработки — btree-индекс не принимает запись длиннее примерно 2700 байт.
    payment_id: IdempotencyKey = Field(
        min_length=1,
        max_length=255,
        description="Идентификатор платежа на стороне банка. Ключ идемпотентности: "
        "повторное уведомление с тем же значением не создаст второй платёж. "
        "Пробелы по краям отбрасываются, написание приводится к нормальной форме NFC, "
        "непечатаемые символы внутри не принимаются.",
    )
    user_id: NumberOnly = Field(gt=0, le=MAX_INT8, description="Идентификатор пользователя в нашей базе.")
    amount: NumberOnly = Field(
        ge=0,
        le=MAX_INT4,
        description="Сумма в том виде, в каком её прислал банк. Единицы не интерпретируются.",
    )
    status: PaymentStatus = Field(
        min_length=1,
        max_length=64,
        description=f"Статус платежа. Подписка активируется только при '{CONFIRMED_STATUS}'. "
        "Регистр и пробелы по краям значения не имеют.",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"payment_id": "abc-123", "user_id": 42, "amount": 4900, "status": "CONFIRMED"}]
        }
    )


class PaymentWebhookResponse(BaseModel):
    """Ответ на уведомление.

    Все исходы, которые мы успели надёжно записать, отдаются с кодом 200. Ретрай со стороны
    банка имеет смысл только когда мы вернули 5xx, то есть действительно не смогли обработать.
    """

    status: Literal["processed", "duplicate", "ignored", "rejected"] = Field(
        description=(
            "processed — платёж записан, подписка продлена. "
            "duplicate — такое уведомление уже обрабатывали, ничего не изменилось. "
            "ignored — статус не CONFIRMED, действий не требуется. "
            "rejected — уведомление сохранено, но разобрать его не удалось."
        )
    )
    payment_id: str | None = Field(default=None, description="Идентификатор платежа из уведомления.")
    subscription_expires_at: datetime | None = Field(
        default=None,
        description="Текущая дата окончания подписки на момент ответа. Повтор её не двигает, "
        "поэтому одинаковые уведомления подряд дают одно и то же значение. Если между ними "
        "прошёл другой платёж этого же пользователя, вернётся сдвинутая им дата.",
    )
    errors: list[str] = Field(
        default_factory=list,
        description="Что стоит знать об этом уведомлении. Обычно причины отказа, но не только: "
        "сюда же попадают неизвестный статус платежа и признак того, что за платёж есть, "
        "а подписки у его владельца нет.",
    )
    event_id: int | None = Field(
        default=None, description="Идентификатор записи в журнале входящих уведомлений."
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "processed",
                    "payment_id": "abc-123",
                    "subscription_expires_at": "2026-09-04T11:47:00Z",
                    "errors": [],
                    "event_id": 1,
                }
            ]
        }
    )

    @classmethod
    def from_outcome(cls, outcome: WebhookOutcome, *, event_id: int) -> PaymentWebhookResponse:
        """Перевод доменного исхода в тело ответа.

        Единственное место, где это делается. Уведомление разбирается из двух точек —
        живой вебхук и переобработка из админки, — и обе обязаны отвечать одинаково.
        """
        return cls(
            status=outcome.code.value,
            payment_id=outcome.payment_id,
            subscription_expires_at=outcome.expires_at,
            errors=list(outcome.errors),
            event_id=event_id,
        )

    @classmethod
    def rejected(cls, errors: list[str], *, event_id: int) -> PaymentWebhookResponse:
        """Тело не удалось разобрать: до доменного слоя дело не дошло."""
        return cls(status=ResultCode.REJECTED.value, errors=errors, event_id=event_id)


class UnauthorizedResponse(BaseModel):
    status: Literal["unauthorized"] = "unauthorized"
    errors: list[str] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Форма любого отказа 4xx и 5xx — одна на все ручки.

    Объявлена моделью, чтобы попадать в схему API: раньше коды 401, 404 и 409 в Swagger
    не значились вовсе, и клиенту приходилось узнавать их формат опытным путём.
    """

    status: Literal["error"] = "error"
    errors: list[str] = Field(default_factory=list)
