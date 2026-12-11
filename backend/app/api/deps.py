from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from ipaddress import ip_address
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import session_scope


async def get_session() -> AsyncIterator[AsyncSession]:
    async with session_scope() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def client_ip(request: Request, *, trust_forwarded_for: bool = False) -> str | None:
    """IP клиента с учётом того, что перед приложением обычно стоит прокси.

    X-Forwarded-For читается только там, где ему можно верить. Заголовок целиком под
    контролем отправителя: пока он принимался безусловно, любой клиент подставлял себе
    любой адрес — и в журнал уведомлений, и в лог неудачного входа в админку. То есть
    единственный след, по которому разбирают подбор пароля, писал сам подбирающий.
    Верить заголовку можно, когда наружу смотрит наш прокси и переписывает его; тогда
    это включается настройкой TRUST_PROXY_HEADERS. По умолчанию — адрес соединения.

    Значение из заголовка вдобавок проверяется, а не берётся на веру: мусор там бывает
    и без злого умысла, RFC 7239 прямо разрешает `unknown` вместо адреса. Колонка в журнале
    имеет тип inet, поэтому непроверенное значение роняло вставку — то есть ломало запись
    уведомления, ради надёжности которой журнал и заведён.
    """
    if trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            candidate = forwarded.split(",")[0].strip()
            if _is_ip(candidate):
                return candidate

    peer = request.client.host if request.client else None
    return peer if peer and _is_ip(peer) else None


def _is_ip(value: str) -> bool:
    try:
        ip_address(value)
    except ValueError:
        return False
    return True


# Схема безопасности, а не просто заголовок. Разница видна в Swagger: с ней появляется
# кнопка Authorize и админ-ручки перестают выглядеть открытыми. Пока токен читался
# обычным Header(), схема API заявляла все четыре ручки доступными без авторизации,
# а вместо кнопки предлагалось безымянное необязательное поле, куда надо было догадаться
# вписать «Bearer <токен>».
bearer_scheme = HTTPBearer(
    auto_error=False,
    description="Токен из ответа POST /auth/login. Вписывать без слова Bearer — его подставит Swagger.",
)

BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


async def require_admin(settings: SettingsDep, credentials: BearerDep = None) -> None:
    """Доступ к админ-API по статическому токену.

    Для тестового задания этого достаточно. В проде здесь была бы полноценная
    аутентификация с сессиями, ролями и правами на отдельные разделы.

    Имя схемы сравнивается без учёта регистра — так требует RFC 7235, и так делает
    ``HTTPBearer``. Собственная сборка строки «Bearer <токен>» этого не умела, и клиент,
    нормализующий заголовки в нижний регистр, получал молчаливый отказ.

    Сам токен сравнивается за постоянное время, как и пароль при входе. Обычное ``!=``
    выходит на первом несовпавшем символе, и по времени ответа токен подбирается
    посимвольно. Странно беречь пароль, которым выдают токен, и не беречь сам токен:
    доступ даёт он.
    """
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode(), settings.admin_token.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Требуется авторизация",
            headers={"WWW-Authenticate": "Bearer"},
        )
