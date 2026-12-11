"""Настройки приложения. Всё читается из окружения, значения по умолчанию рассчитаны
на локальный запуск, чтобы `docker compose up` работал без правки конфигов."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Демонстрационные значения для локального запуска. Вынесены в константы, чтобы проверка
# «не оставили ли дефолт» сравнивала с ними напрямую, а не лазила в потроха pydantic
# за Settings.model_fields[...].default.
DEMO_ADMIN_TOKEN = "local-dev-token"
DEMO_ADMIN_LOGIN = "admin"
DEMO_ADMIN_PASSWORD = "admin"

# Минимальная длина того, что защищает доступ. Ровно та же мысль, что и с дефолтами:
# охранник ловит ошибку оператора, а пустая строка — самая частая из них.
MIN_SECRET_LENGTH = 12


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Перечисление, а не свободная строка. От точного совпадения с "production" зависит
    # проверка ниже, и со свободным типом ENV=Production поднимал бы сервис в интернет
    # с локальными послаблениями, а охранник молчал бы. Опечатка должна быть отказом
    # при старте, а не тихим отключением защиты.
    env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://postgres:password@localhost:5432/subscriptions"

    # Предел на размер тела вебхука. Ручка открыта наружу и не аутентифицирована,
    # а тело целиком буферизуется в память и целиком уезжает в jsonb. Без предела
    # несколько параллельных запросов на десятки мегабайт выедают память.
    max_body_bytes: int = Field(default=1 * 1024 * 1024, ge=1024, le=32 * 1024 * 1024)

    # Предел вложенности JSON. Разбор рекурсивный, и несколько килобайт вида "[[[[..."
    # роняют его по глубине стека раньше, чем по объёму.
    #
    # Верхняя граница здесь так же важна, как нижняя: обход тела тоже рекурсивный, поэтому
    # большое значение не снимает ограничение, а переносит падение из разбора в обход —
    # то есть меняет честный отказ на 500 без записи в журнал. 512 заведомо ниже предела
    # рекурсии Python при штатном лимите.
    max_json_depth: int = Field(default=64, ge=1, le=512)

    # Срок, на который активируется подписка при подтверждённом платеже.
    # Нижняя граница обязательна: при отрицательном значении каждый подтверждённый платёж
    # выставлял бы дату окончания в прошлое. Ответ processed, платёж записан, доступа нет —
    # опечатка в переменной окружения тихо отбирает доступ у всех плативших.
    #
    # Верхняя не менее обязательна, и ломается она хуже. Потолок даты подписки прикрывает
    # накопление продлений, но само выражение now() + interval считается до него, и при
    # достаточно большом периоде Postgres отвечает «timestamp out of range». Драйвер
    # заворачивает это в DataError, то есть в «отказ по данным», а такой отказ означает
    # ответ 200 rejected: банк не повторит, платёж потерян молча, и в журнале обвинён
    # безупречный payload отправителя. Десять лет — заведомо больше любого разумного тарифа.
    subscription_period_days: int = Field(default=30, ge=1, le=3650)

    # Завести демонстрационных пользователей при старте. Нужно, чтобы пример из Swagger
    # с user_id = 42 работал сразу. В проде остаётся выключенным.
    seed_demo_data: bool = False

    # Проверка подписи входящего уведомления.
    # Выключена по умолчанию, чтобы эндпоинт можно было дёрнуть curl'ом сразу после старта.
    # Формат заголовка повторяет распространённую схему: "t=<unix_ts>,s=<hex hmac sha256>",
    # где подписывается строка "<unix_ts>.<сырое тело запроса>".
    webhook_signature_enabled: bool = False
    webhook_signature_secret: str = ""
    webhook_signature_header: str = Field(default="X-Signature", min_length=1)
    # Окно допустимого расхождения времени, защита от повторной отправки перехваченного запроса.
    # Границы обязательны: отрицательное значение делает условие «время вышло» истинным всегда,
    # то есть отбивает каждое подписанное уведомление, а слишком большое отключает саму защиту.
    # Оба случая — тихая поломка от одной опечатки в переменной окружения.
    webhook_signature_tolerance_seconds: int = Field(default=300, ge=1, le=3600)

    # Админ-панель. Статический токен: для тестового задания этого достаточно,
    # в проде здесь была бы полноценная аутентификация с сессиями и правами.
    admin_token: str = DEMO_ADMIN_TOKEN
    admin_login: str = DEMO_ADMIN_LOGIN
    admin_password: str = DEMO_ADMIN_PASSWORD

    # Страховка от зависших транзакций: запрос и ожидание блокировки ограничены по времени,
    # иначе одна залипшая транзакция выедает пул соединений.
    # ge=1, потому что 0 в Postgres означает «без ограничения», то есть ровно отключение
    # той страховки, ради которой эти настройки заведены.
    statement_timeout_ms: int = Field(default=5000, ge=1)
    lock_timeout_ms: int = Field(default=3000, ge=1)

    cors_origins: list[str] = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
    ]

    # Верить ли X-Forwarded-For. Включать только когда наружу смотрит наш прокси и сам
    # переписывает этот заголовок: иначе любой клиент подставляет себе любой адрес,
    # и подбирающий пароль сам пишет тот след, по которому его собираются искать.
    trust_proxy_headers: bool = False

    # Показывать ли Swagger и схему API. Локально это половина смысла проекта — уведомление
    # отправляется прямо из браузера, — а снаружи это подробная карта всех ручек вместе
    # с примером входа. По умолчанию включено, в проде выключается.
    docs_enabled: bool = True

    @field_validator("database_url")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        """Привести строку подключения к асинхронному драйверу.

        Хостинги отдают адрес базы в виде postgres:// или postgresql://, а asyncpg работает
        только с postgresql+asyncpg://. Без приведения приложение падало бы при старте
        на чужой платформе, и разбираться пришлось бы по невнятной ошибке драйвера.
        """
        for prefix in ("postgresql+asyncpg://", "postgresql+psycopg://"):
            if value.startswith(prefix):
                return value
        for prefix in ("postgresql://", "postgres://"):
            if value.startswith(prefix):
                return "postgresql+asyncpg://" + value[len(prefix) :]
        return value

    def unsafe_settings(self) -> list[str]:
        """Настройки, с которыми сервис нельзя выставлять наружу.

        Выключенная подпись удобна локально: эндпоинт дёргается curl'ом сразу после старта.
        В интернете это означает, что кто угодно, зная адрес, шлёт себе подтверждение оплаты
        и получает подписку — по периоду за запрос, без ограничений. Демо-пользователи там же:
        они делают подбор ненужным, потому что известны заранее.

        Список считается всегда, независимо от ENV, и используется дважды: при ENV=production
        он превращается в отказ стартовать, при остальных — в предупреждение в логе. Второе
        нужно потому, что запретить послабления вне прода нельзя (иначе локальный запуск
        перестанет быть однокомандным), а поднять сервис наружу с ENV=test — можно.
        Молчать в этом случае значило бы оставить оператора без единого сигнала.
        """
        unsafe = []
        if not self.webhook_signature_enabled:
            unsafe.append("WEBHOOK_SIGNATURE_ENABLED=false")
        elif len(self.webhook_signature_secret) < MIN_SECRET_LENGTH:
            unsafe.append(f"WEBHOOK_SIGNATURE_SECRET короче {MIN_SECRET_LENGTH} символов")
        if self.seed_demo_data:
            unsafe.append("SEED_DEMO_DATA=true")

        # Проверяется и «не дефолт», и «не слишком коротко». Одного первого мало:
        # ADMIN_TOKEN="" дефолтом не является, охранник его пропускал, а защищает он ничего.
        for name, value, default, minimum in (
            ("ADMIN_TOKEN", self.admin_token, DEMO_ADMIN_TOKEN, MIN_SECRET_LENGTH),
            ("ADMIN_LOGIN", self.admin_login, DEMO_ADMIN_LOGIN, 1),
            ("ADMIN_PASSWORD", self.admin_password, DEMO_ADMIN_PASSWORD, MIN_SECRET_LENGTH),
        ):
            if value == default:
                unsafe.append(f"{name} оставлен по умолчанию")
            elif len(value) < minimum:
                unsafe.append(f"{name} короче {minimum} символов")

        if self.docs_enabled:
            unsafe.append("DOCS_ENABLED=true")

        return unsafe

    @model_validator(mode="after")
    def refuse_unsafe_production(self) -> Settings:
        """С ENV=production небезопасные настройки — это отказ стартовать.

        Падение при старте — единственный надёжный способ об этом сообщить. Предупреждение
        в логе прочитают уже после того, как кто-нибудь этим воспользуется.
        """
        if self.env != "production":
            return self

        unsafe = self.unsafe_settings()
        if unsafe:
            raise ValueError(
                "ENV=production запрещает такие настройки: " + ", ".join(unsafe) + ". "
                "Либо задайте их, либо поднимайте сервис с ENV=development."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
