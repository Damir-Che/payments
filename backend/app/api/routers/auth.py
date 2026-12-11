"""Вход в админ-панель.

Логин с паролем из переменных окружения и статический токен в ответ. Для тестового задания
этого достаточно: цель авторизации здесь — не пускать посторонних к списку платежей,
а не построить полноценную систему прав. В проде это был бы отдельный сервис сессий.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import SettingsDep, client_ip
from app.core.logging import get_logger

router = APIRouter(tags=["Авторизация"])
log = get_logger(__name__)


class LoginRequest(BaseModel):
    login: str = Field(min_length=1)
    password: str = Field(min_length=1)

    model_config = ConfigDict(json_schema_extra={"examples": [{"login": "admin", "password": "admin"}]})


class LoginResponse(BaseModel):
    token: str
    login: str


@router.post("/auth/login", response_model=LoginResponse, summary="Вход в админ-панель")
async def login(request: Request, payload: LoginRequest, settings: SettingsDep) -> LoginResponse:
    # Сравниваются байты, а не строки: compare_digest для str работает только с ASCII
    # и на кириллице в пароле бросает TypeError. Отдавать 500 вместо честного 401
    # из-за одной буквы — плохой размен.
    login_ok = hmac.compare_digest(payload.login.encode(), settings.admin_login.encode())
    password_ok = hmac.compare_digest(payload.password.encode(), settings.admin_password.encode())
    # Оба сравнения выполняются всегда и за постоянное время, чтобы по времени ответа
    # нельзя было понять, угадан логин или нет.
    if not (login_ok and password_ok):
        # Неудачные попытки логируются: без этого подбор пароля не оставляет вообще
        # никакого следа, а вебхук про неудачную подпись пишет. Сам логин в запись не идёт —
        # в это поле отправитель волен положить что угодно, включая чужой секрет.
        log.warning(
            "admin.login_failed",
            request_ip=client_ip(request, trust_forwarded_for=settings.trust_proxy_headers),
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный логин или пароль")
    return LoginResponse(token=settings.admin_token, login=settings.admin_login)
