"""Проверка подписи входящего уведомления.

Эндпоинт вебхука по определению открыт наружу и не защищён обычной авторизацией. Без подписи
кто угодно, зная формат тела, выдаёт себе подписки. Поэтому проверка есть, но по умолчанию
выключена: у каждого банка свой формат заголовка, а с выключенной проверкой эндпоинт можно
дёрнуть curl'ом сразу после запуска.

Формат заголовка взят распространённый: ``t=<unix_ts>,s=<hex hmac_sha256>``, где подписывается
строка ``"<unix_ts>.<сырое тело>"``. Метка времени внутри подписи нужна, чтобы перехваченный
когда-то валидный запрос нельзя было отправить повторно.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SignatureCheck:
    """Итог проверки подписи.

    ``checked`` отделяет «проверили и сошлось» от «не проверяли». Разница не бухгалтерская:
    на ту же колонку опирается запрет переобрабатывать неподписанные уведомления. Если бы
    выключенная проверка писала в журнал ``valid=True``, то включение подписи после периода
    работы без неё не закрыло бы ничего из накопленного — всё оно числилось бы подписанным.
    """

    valid: bool
    reason: str | None = None
    checked: bool = True

    def __post_init__(self) -> None:
        """У отказа всегда есть причина.

        Она уходит и в журнал, и в ответ отправителю, поэтому «не сошлось, а почему —
        неизвестно» здесь недопустимо. Инвариант объявлен здесь, а не подпёрт запасным
        значением на месте использования: запасное значение — это недостижимая ветка,
        которая молча подменяет забытую причину вместо того, чтобы указать на ошибку.
        """
        if not self.valid and not self.reason:
            raise ValueError("SignatureCheck без причины отказа")

    @property
    def recorded_validity(self) -> bool | None:
        """Что писать в журнал: None означает «проверка не проводилась»."""
        return self.valid if self.checked else None


def build_signature_header(body: bytes, secret: str, timestamp: int | None = None) -> str:
    """Собрать заголовок подписи. Используется в тестах: боевую подпись ставит банк."""
    ts = int(time.time()) if timestamp is None else timestamp
    digest = _digest(ts, body, secret)
    return f"t={ts},s={digest}"


def verify_signature(
    *,
    header_value: str | None,
    body: bytes,
    secret: str,
    tolerance_seconds: int,
    now: int | None = None,
) -> SignatureCheck:
    if not secret:
        return SignatureCheck(False, "signature_secret_not_configured")
    if not header_value:
        return SignatureCheck(False, "signature_header_missing")

    parts = dict(piece.split("=", 1) for piece in header_value.split(",") if "=" in piece)
    raw_ts, provided = parts.get("t"), parts.get("s")
    if not raw_ts or not provided:
        return SignatureCheck(False, "signature_header_malformed")

    try:
        timestamp = int(raw_ts)
    except ValueError:
        return SignatureCheck(False, "signature_timestamp_malformed")

    current = int(time.time()) if now is None else now
    if abs(current - timestamp) > tolerance_seconds:
        return SignatureCheck(False, "signature_timestamp_out_of_tolerance")

    expected = _digest(timestamp, body, secret)
    # Сравнение за постоянное время: обычное == раскрывает подпись побайтово по времени ответа.
    # Сравниваются байты: значение приходит из заголовка, то есть из внешнего мира, а для str
    # compare_digest поддерживает только ASCII и на произвольном байте бросает TypeError.
    if not hmac.compare_digest(expected.encode(), provided.encode()):
        return SignatureCheck(False, "signature_mismatch")

    return SignatureCheck(True)


def _digest(timestamp: int, body: bytes, secret: str) -> str:
    payload = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
