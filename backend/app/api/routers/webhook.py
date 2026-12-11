"""Эндпоинт приёма уведомлений от банка.

Порядок действий сознательно линейный и читается сверху вниз: читаем сырое тело,
проверяем подпись, сохраняем уведомление в журнал **до** любого разбора и коммитим это
отдельной транзакцией, разбираем тело, отдаём обработку в use case.

Нумерации здесь нет намеренно. Ветка с неудачной подписью тоже пишет в журнал, но не
проходит остальные шаги, поэтому единый пронумерованный список расходился бы с кодом
на первом же условии — а читателю пришлось бы держать в голове два разных порядка.

Тело разбирается вручную, а не объявлением Pydantic-модели в сигнатуре, ровно ради записи
в журнал: если отдать валидацию фреймворку, то запрос с битым телом отлетит с 422 раньше,
чем мы успеем его сохранить, и факт обращения банка потеряется. Схема для Swagger при этом
объявлена явно через openapi_extra, поэтому страница /docs остаётся полноценной.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import SessionDep, SettingsDep, client_ip
from app.core.config import Settings
from app.core.db import transaction
from app.core.limits import MAX_EVENT_KEY
from app.core.logging import get_logger
from app.core.security import SignatureCheck, verify_signature
from app.core.text import canonical_key, depth_of, storable
from app.models import EventStatus
from app.repositories import WebhookEventRepository
from app.schemas.webhook import (
    PaymentWebhookRequest,
    PaymentWebhookResponse,
    UnauthorizedResponse,
)
from app.use_cases.parse_and_process import parse_and_process, refuse

router = APIRouter(tags=["Вебхук банка"])
log = get_logger(__name__)

# Заголовки, значения которых сохраняются в журнал. Всё остальное маскируется.
#
# Разрешительный список, а не запретительный. Секрет приходит под тем именем, которое
# выбрал банк: X-Api-Key, X-Auth-Token, подпись — у каждого своё. Перечислить заранее все
# опасные имена нельзя, а промах означает ключ в базе открытым текстом и на виду в админке.
# Перечислить полезные — можно, и цена промаха здесь всего лишь звёздочки в журнале.
JOURNALLED_HEADERS = frozenset(
    {
        "content-type",
        "content-length",
        "user-agent",
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "x-forwarded-for",
        "x-forwarded-proto",
        "x-real-ip",
        "x-request-id",
    }
)


@dataclass(frozen=True, slots=True)
class IncomingWebhook:
    """Обращение банка в том виде, в каком его можно положить в журнал.

    Собирается до всякой валидации, поэтому существует даже для запроса с битым телом:
    сохранить обращение важнее, чем сохранить его удобным.

    ``payload`` — то, что прислал банк, дословно: по нему идёт валидация.
    ``for_journal`` — та же структура, очищенная до вида, который примет Postgres.
    Разделение существует ради одного: очистка не должна дотягиваться до значений,
    по которым принимаются решения. Подменённый символ в ``payment_id`` превратил бы
    два разных платежа банка в один.

    Тип ``Any`` здесь осознанный: банк может прислать массив, строку или число, и ни одно
    из них вебхуком не является. Разбирается это один раз, в ``payment_id``.
    """

    raw_body: bytes
    payload: Any
    for_journal: Any
    headers: dict[str, str]
    ip: str | None
    json_error: str | None

    @property
    def payload_cleaned(self) -> bool:
        """Отличается ли то, что легло в журнал, от того, что прислал банк.

        Признак нужен как факт записи: разбирать очищенную копию заново нельзя, иначе
        платёж пройдёт под идентификатором, которого у банка нет.

        Сравниваются обе копии, которые здесь и так есть. Восстанавливать этот факт позже
        по тексту ошибки валидации нельзя: ограничения длины в pydantic срабатывают раньше
        валидаторов, поэтому у тела, отбитого по длине, в сообщении об ошибке не будет
        ни слова про символ, из-за которого копию пришлось чинить.

        Любая ошибка разбора означает то же самое, и это второе условие не для полноты:
        сравнение копий её не ловит. Тело больше предела и тело со слишком глубокой
        вложенностью сохраняются заглушкой, нечитаемые байты — с заменёнными символами,
        пустое тело и JSON `null` — пустым объектом. Во всех этих случаях в журнале лежит
        не то, что прислал банк, а сравнение отчитывалось бы о совпадении, потому что
        подмена случилась раньше него.
        """
        return self.json_error is not None or self.for_journal != self.payload

    @property
    def payment_id(self) -> str | None:
        """payment_id из тела, если он там есть и похож на идентификатор.

        Значение обрезается до ``MAX_EVENT_KEY`` и приводится к тому же написанию, что
        и ключ платежа: края обрезаются, форма нормализуется в NFC. Иначе уведомление
        не находится в админке по тому идентификатору, под которым прошёл платёж, —
        на экране строки одинаковые, а в базе разные байты.

        Это поле журнала для поиска, а не источник истины: полное тело всё равно лежит
        рядом в ``raw_payload``, дословно и без нормализации.

        Обрезка обязательна, а не косметическая. На ``event_key`` стоит btree-индекс,
        а индексная запись в Postgres не может быть длиннее примерно 2700 байт. Строка
        сюда попадает до валидации схемой, поэтому длину её задаёт отправитель: три тысячи
        случайных символов роняли INSERT, и уведомление терялось целиком — 500 и ни одной
        строки в базе. Сжимаемая строка той же длины проходила, потому что индекс её жмёт,
        так что баг воспроизводился только на несжимаемых данных.

        Значение длиннее предела схемы (255) валидным payment_id всё равно не будет:
        такое уведомление получит rejected, а обрезанный ключ останется для поиска.
        """
        fields = self.for_journal if isinstance(self.for_journal, dict) else {}
        value = fields.get("payment_id")
        # bool исключён явно: в Python он подкласс int, и «true» превращался в ключ
        # поиска «True» — значение, которого банк не присылал, а искать по нему потом
        # пришлось бы вперемешку все такие уведомления.
        if isinstance(value, bool) or not isinstance(value, str | int):
            return None
        return canonical_key(str(value))[:MAX_EVENT_KEY] or None


@router.post(
    "/webhook/payment",
    response_model=PaymentWebhookResponse,
    status_code=status.HTTP_200_OK,
    summary="Уведомление банка об оплате",
    responses={
        200: {
            "description": (
                "Уведомление принято и надёжно записано. Возможные значения поля status: "
                "processed, duplicate, ignored, rejected. Повторная отправка того же "
                "payment_id вернёт duplicate и не изменит подписку."
            ),
            "model": PaymentWebhookResponse,
        },
        401: {
            "description": "Проверка подписи включена и не прошла.",
            "model": UnauthorizedResponse,
        },
        500: {
            "description": (
                "Не смогли обработать уведомление. Единственный случай, когда банку "
                "имеет смысл повторить запрос."
            )
        },
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": PaymentWebhookRequest.model_json_schema(),
                    "example": {
                        "payment_id": "abc-123",
                        "user_id": 42,
                        "amount": 4900,
                        "status": "CONFIRMED",
                    },
                }
            },
        }
    },
)
async def payment_webhook(
    request: Request,
    session: SessionDep,
    settings: SettingsDep,
) -> PaymentWebhookResponse | JSONResponse:
    incoming = await _read_incoming(request, settings)

    signature = _check_signature(request, incoming, settings)
    if not signature.valid:
        return await _refuse_unsigned(session, incoming, signature)

    event_id = await _record(session, incoming, event_status=EventStatus.RECEIVED, signature=signature)

    if incoming.json_error is not None:
        return await refuse(session, event_id, [incoming.json_error])

    return await parse_and_process(session, settings, event_id=event_id, payload=incoming.payload)


async def _read_incoming(request: Request, settings: Settings) -> IncomingWebhook:
    """Всё, что можно узнать об обращении, не доверяя его содержимому.

    Тело читается потоком с потолком по размеру: ручка открыта наружу и не аутентифицирована,
    а содержимое целиком буферизуется в память и целиком уезжает в jsonb.

    Разобранное тело хранится в двух видах, и это не дублирование. ``payload`` — то, что
    прислал банк, дословно: по нему идёт валидация, и подменять там ничего нельзя.
    ``for_journal`` — очищенная копия для записи в базу, потому что сохранить испорченное
    тело важнее, чем сохранить его дословно, а Postgres дословное просто не примет.
    """
    raw_body, too_large = await _read_body(request, limit=settings.max_body_bytes)
    headers = {
        name: (value if name.lower() in JOURNALLED_HEADERS else "***")
        for name, value in request.headers.items()
    }

    if too_large:
        payload, json_error = f"<тело больше {settings.max_body_bytes} байт, не сохранено>", "body_too_large"
    elif not raw_body:
        payload, json_error = {}, "empty_body"
    else:
        payload, json_error = _parse_json(raw_body, max_depth=settings.max_json_depth)

    # Колонка jsonb объявлена NOT NULL, поэтому тело `null` сохраняется пустым объектом.
    # Подстановка делается здесь, а не в репозитории, ровно ради признака ниже: подмена,
    # случившаяся после сравнения копий, для него невидима, и `null` уходил бы в журнал
    # как честно сохранённое тело.
    journal_payload = storable(payload, max_depth=settings.max_json_depth)

    return IncomingWebhook(
        raw_body=raw_body,
        payload=payload,
        for_journal=journal_payload if journal_payload is not None else {},
        headers=storable(headers, max_depth=2),
        ip=client_ip(request, trust_forwarded_for=settings.trust_proxy_headers),
        json_error=json_error,
    )


def _parse_json(raw_body: bytes, *, max_depth: int) -> tuple[Any, str | None]:
    """Разобрать тело так, чтобы ни одно значение внутри не уронило запись в журнал.

    JSON разрешает заметно больше, чем принимает Postgres, и каждое расхождение стоило
    нам одинаково: вставка падала внутри записи в журнал, банк получал 500 — единственный
    код, означающий «повтори», — а повтор упирался в то же самое. Уведомление терялось
    целиком при списанных деньгах.

    Закрыты все известные расхождения:

    * ``NaN`` и ``Infinity`` — json.loads принимает их по умолчанию, jsonb не принимает;
    * числа вроде ``1e400``, которые превращаются в бесконечность уже при разборе;
    * целые литералы длиннее 4300 цифр — ``int()`` бросает голый ``ValueError``, а он
      не подкласс ``JSONDecodeError`` и мимо обычного перехвата улетает наружу;
    * вложенность, которой хватает, чтобы кончился стек;
    * строки с нулевым байтом и суррогатами — этим занимается ``storable`` при записи.

    Порядок except важен: ``JSONDecodeError`` наследуется от ``ValueError``.
    """
    try:
        payload = json.loads(raw_body, parse_constant=_reject_constant, parse_float=_finite_float)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return raw_body.decode("utf-8", errors="replace"), "invalid_json"
    except RecursionError:
        # Разбор рекурсивный, и глубину стека здесь задаёт отправитель.
        return "<слишком глубокая вложенность>", "payload_too_deep"
    except ValueError:
        return "<число, которое нельзя сохранить>", "unsupported_number"

    # Предел проверяется на единицу шире, чем разрешено: depth_of останавливается,
    # едва достигнув потолка, поэтому сравнение с самим потолком отбивало и тело
    # ровно допустимой глубины. Настройка MAX_JSON_DEPTH=64 обязана пропускать 64.
    if depth_of(payload, limit=max_depth + 1) > max_depth:
        return "<слишком глубокая вложенность>", "payload_too_deep"
    return payload, None


def _reject_constant(name: str) -> float:
    """NaN и Infinity разрешены синтаксисом JSON, но не существуют для jsonb."""
    raise ValueError(f"unsupported_json_constant:{name}")


def _finite_float(raw: str) -> float:
    """Число вроде 1e400 разбирается в бесконечность молча, без участия parse_constant."""
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("number_out_of_range")
    return value


async def _read_body(request: Request, *, limit: int) -> tuple[bytes, bool]:
    """Тело целиком, но не больше предела. Второй элемент — признак превышения.

    Читается потоком, а не ``request.body()``: иначе предел проверялся бы уже после того,
    как всё легло в память, то есть после того, как вред нанесён.
    """
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return b"", True
        chunks.append(chunk)
    return b"".join(chunks), False


def _check_signature(request: Request, incoming: IncomingWebhook, settings: Settings) -> SignatureCheck:
    """Граница безопасности: неподписанный запрос не доходит до бизнес-логики.

    Проверяется до разбора тела — при любом его содержимом.

    Единственное исключение — тело, которое мы не дочитали из-за предела по размеру.
    Подпись считается от тела, а его у нас нет: проверка по обрезку сравнивала бы
    подпись с пустой строкой и объявляла бы честное уведомление подделкой. Хуже того,
    запись легла бы с signature_valid=false, и переобработка законного уведомления
    оказалась бы запрещена навсегда. Такое обращение честнее пометить непроверенным
    и отбить дальше по размеру, а не по подписи.
    """
    if not settings.webhook_signature_enabled or incoming.json_error == "body_too_large":
        # Не «проверили и сошлось», а «не проверяли»: разница видна в журнале и определяет,
        # можно ли будет переобработать это уведомление из админки.
        return SignatureCheck(valid=True, checked=False)

    return verify_signature(
        header_value=request.headers.get(settings.webhook_signature_header),
        body=incoming.raw_body,
        secret=settings.webhook_signature_secret,
        tolerance_seconds=settings.webhook_signature_tolerance_seconds,
    )


async def _record(
    session: AsyncSession,
    incoming: IncomingWebhook,
    *,
    event_status: EventStatus,
    signature: SignatureCheck,
    data_errors: list[str] | None = None,
    response_body: dict | None = None,
) -> int:
    """Журналируем факт получения отдельной транзакцией.

    Отдельной намеренно: если дальнейшая обработка упадёт, запись о полученном уведомлении
    всё равно останется, и его можно будет переобработать из админки, не прося банк
    прислать заново.
    """
    async with transaction(session):
        event = await WebhookEventRepository(session).create(
            raw_payload=incoming.for_journal,
            headers=incoming.headers,
            request_ip=incoming.ip,
            signature_valid=signature.recorded_validity,
            payload_cleaned=incoming.payload_cleaned,
            status=event_status,
            data_errors=data_errors,
            event_key=incoming.payment_id,
            response_body=response_body,
        )
        return event.id


async def _refuse_unsigned(
    session: AsyncSession, incoming: IncomingWebhook, signature: SignatureCheck
) -> JSONResponse:
    """Единственный ответ, который уходит не с кодом 200."""
    # Причина у неудачной проверки есть всегда: verify_signature называет её в каждой
    # из своих веток отказа, и запасное значение здесь было бы недостижимым кодом.
    reason = signature.reason
    # Тот же объект уходит и в журнал, и в сеть: единственный ответ не с кодом 200 —
    # тем более тот, о котором будут спорить, — должен быть записан ровно таким, каким
    # его увидел отправитель.
    response = UnauthorizedResponse(errors=[reason])
    await _record(
        session,
        incoming,
        event_status=EventStatus.UNAUTHORIZED,
        signature=signature,
        data_errors=[reason],
        response_body=response.model_dump(mode="json"),
    )
    log.warning("webhook.unauthorized", reason=reason, request_ip=incoming.ip)
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content=response.model_dump(),
    )
