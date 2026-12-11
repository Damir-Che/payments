"""Настройки: приведение строки подключения и отказ подниматься в небезопасном проде.

Приведение строки — мелочь, без которой приложение падает при первом же запуске на любом
хостинге: они отдают адрес базы в формате postgres:// или postgresql://, а asyncpg такие
префиксы не понимает.

Проверки прода — не мелочь. Локальные послабления существуют ради того, чтобы эндпоинт
дёргался curl'ом сразу после запуска. В интернете те же настройки означают, что подписку
себе выпишет кто угодно, кто знает адрес.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from tests.conftest import _refuse_non_test_database


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            "postgres://user:pass@host:5432/db",
            "postgresql+asyncpg://user:pass@host:5432/db",
        ),
        (
            "postgresql://user:pass@host:5432/db",
            "postgresql+asyncpg://user:pass@host:5432/db",
        ),
        (
            "postgresql+asyncpg://user:pass@host:5432/db",
            "postgresql+asyncpg://user:pass@host:5432/db",
        ),
    ],
)
def test_database_url_is_normalized(given: str, expected: str):
    assert Settings(database_url=given).database_url == expected


def test_password_with_special_characters_survives():
    """Пароли с двоеточиями и слешами приводятся без потерь: режется только префикс."""
    given = "postgres://user:p%40ss:word@host:5432/db"
    assert Settings(database_url=given).database_url == ("postgresql+asyncpg://user:p%40ss:word@host:5432/db")


@pytest.mark.parametrize(
    "database_url",
    [
        "postgresql+asyncpg://postgres:password@localhost:5432/subscriptions",
        "postgresql+asyncpg://postgres:password@prod-host:5432/payments",
        "postgresql+asyncpg://u:p@h:5432/",
    ],
    ids=["боевое имя", "чужая база", "имя пустое"],
)
def test_suite_refuses_to_wipe_a_non_test_database(monkeypatch, database_url: str):
    """Обвязка тестов делает DROP SCHEMA. Проверка имени — единственное, что стоит между
    прогоном и данными, и README сам подводит к беде: в одном разделе предлагает
    экспортировать боевой DATABASE_URL, в соседнем — запустить make test.

    Тест существует потому, что мутация «снять проверку» не ломала ни одного другого:
    защита была, а доказательства её работы не было.
    """
    monkeypatch.setattr(get_settings(), "database_url", database_url)

    with pytest.raises(RuntimeError, match="удаляют схему"):
        _refuse_non_test_database()


def test_suite_accepts_a_test_database(monkeypatch):
    """Обратная сторона: на настоящей тестовой базе проверка не должна мешать."""
    monkeypatch.setattr(get_settings(), "database_url", "postgresql+asyncpg://u:p@h:5432/subscriptions_test")

    _refuse_non_test_database()


SAFE_PRODUCTION = {
    "env": "production",
    "webhook_signature_enabled": True,
    "webhook_signature_secret": "secret-long-enough",
    "seed_demo_data": False,
    "admin_token": "token-long-enough",
    "admin_login": "real-operator",
    "admin_password": "password-long-enough",
    "docs_enabled": False,
}


def test_safe_production_settings_are_accepted():
    assert Settings(**SAFE_PRODUCTION).env == "production"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("webhook_signature_enabled", False),
        ("webhook_signature_secret", ""),
        ("webhook_signature_secret", "short"),
        ("seed_demo_data", True),
        ("admin_token", "local-dev-token"),
        ("admin_token", ""),
        ("admin_token", "short"),
        ("admin_login", "admin"),
        ("admin_login", ""),
        ("admin_password", "admin"),
        ("admin_password", ""),
        ("admin_password", "short"),
        ("docs_enabled", True),
    ],
    ids=[
        "подпись выключена",
        "секрет подписи пуст",
        "секрет подписи короткий",
        "демо-пользователи заводятся",
        "токен по умолчанию",
        "токен пустой",
        "токен короткий",
        "логин по умолчанию",
        "логин пустой",
        "пароль по умолчанию",
        "пароль пустой",
        "пароль короткий",
        "схема API открыта",
    ],
)
def test_unsafe_production_settings_refuse_to_start(field: str, value: object):
    """Падение при старте — единственный надёжный способ сообщить о такой ошибке.

    Предупреждение в логе прочитают уже после того, как кто-нибудь этим воспользуется.
    """
    with pytest.raises(ValidationError):
        Settings(**(SAFE_PRODUCTION | {field: value}))


@pytest.mark.parametrize("env", ["Production", "PRODUCTION", "prod", "prd", " production"])
def test_env_typo_does_not_silently_disable_the_guard(env: str):
    """Вся защита висела на точном совпадении строки.

    С ENV=Production сервис поднимался с выключенной подписью и демо-пользователями,
    а охранник молчал — то есть опечатка тихо отключала проверку, которую комментарий
    рядом обещает как непреодолимую. Перечисление превращает опечатку в отказ при старте.
    """
    with pytest.raises(ValidationError):
        Settings(env=env)


def test_local_defaults_are_still_allowed_outside_production():
    """Вне прода послабления остаются: иначе локальный запуск перестанет быть однокомандным."""
    settings = Settings(env="development", webhook_signature_enabled=False, seed_demo_data=True)
    assert settings.webhook_signature_enabled is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("subscription_period_days", 0),
        ("subscription_period_days", -30),
        ("subscription_period_days", 107_000_000),
        ("statement_timeout_ms", 0),
        ("lock_timeout_ms", 0),
    ],
)
def test_values_that_quietly_break_things_are_refused(field: str, value: int):
    """Отрицательный период выставлял бы дату окончания в прошлое: платёж есть, доступа нет.

    Верхняя граница нужна не меньше нижней, и ломается хуже. Потолок даты прикрывает
    накопление продлений, но выражение now() + interval считается до него, и на достаточно
    большом периоде Postgres отвечает «timestamp out of range». Драйвер заворачивает это
    в DataError, то есть в «отказ по данным», а такой отказ означает ответ 200 rejected:
    банк не повторит, платёж потерян молча, и обвинён при этом безупречный payload.

    Нулевой таймаут в Postgres означает «без ограничения», то есть отключение той самой
    страховки, ради которой настройка заведена.
    """
    with pytest.raises(ValidationError):
        Settings(**{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_json_depth", 100_000),
        ("max_json_depth", 513),
        ("max_body_bytes", 1024**4),
    ],
    ids=["глубина 100000", "глубина за пределом", "тело в терабайт"],
)
def test_limits_without_upper_bound_are_refused(field: str, value: int):
    """Настройка, «снимающая ограничение», на деле переносила падение в другое место.

    MAX_JSON_DEPTH без верхней границы принимался молча, а обход тела рекурсивный:
    глубокое тело давало RecursionError и 500 без записи в журнал. Верхняя граница
    здесь так же обязательна, как нижняя.
    """
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def test_unsafe_settings_are_listed_outside_production_too():
    """Вне прода послабления разрешены, но перечислены — их видно при старте.

    Запретить их нельзя: локальный запуск перестанет быть однокомандным. Но сервис,
    выставленный наружу с ENV=test, выглядит рабочим и раздаёт подписки любому,
    а охранник проверяет только production. Без этого списка оператор не получал
    вообще никакого сигнала.
    """
    unsafe = Settings(env="test", webhook_signature_enabled=False, seed_demo_data=True).unsafe_settings()

    assert any("WEBHOOK_SIGNATURE_ENABLED" in item for item in unsafe), unsafe
    assert any("SEED_DEMO_DATA" in item for item in unsafe), unsafe


def test_safe_settings_produce_an_empty_list():
    assert Settings(**SAFE_PRODUCTION).unsafe_settings() == []
