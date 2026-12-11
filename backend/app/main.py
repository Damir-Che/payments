from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Request, status
from fastapi.applications import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.api.routers import admin, auth, health, webhook
from app.core.config import get_settings
from app.core.db import dispose_engine
from app.core.logging import configure_logging, get_logger, request_id_var
from app.schemas.webhook import describe_validation_errors

API_DESCRIPTION = """
Сервис принимает уведомления банка об оплате подписки.

### Как проверить идемпотентность прямо здесь

1. Раскройте `POST /webhook/payment`, нажмите **Try it out** и отправьте пример как есть.
   В ответе будет `"status": "processed"` и дата окончания подписки.
2. Отправьте тот же запрос ещё раз, ничего не меняя. Ответ станет `"status": "duplicate"`,
   а `subscription_expires_at` останется прежним: повтор не создаёт второй платёж
   и не продлевает подписку. Поле показывает текущую дату окончания подписки, поэтому
   оно сдвинется, если между повторами прошёл другой платёж этого же пользователя.

   Оговорка про одновременность: если повтор придёт ровно в тот момент, когда первое
   уведомление ещё не закоммичено, второй запрос будет ждать его исхода и может упереться
   в таймаут блокировки. Тогда придёт **5xx**, а не `duplicate` — и это правильный ответ:
   мы не знаем, чем кончился первый, и просим банк повторить. Платёж при этом не теряется.
3. Поменяйте `payment_id` на новый и отправьте снова. Теперь `"status": "processed"`,
   а дата окончания сдвинется ещё на 30 дней от предыдущей.

### Коды ответа

Всё, что удалось надёжно записать, возвращается с кодом **200**, включая отказы: банк
не должен повторять запрос из-за проблем на нашей стороне. Единственный повод для повтора —
код **5xx**. Отдельно стоит **401**: это граница безопасности при включённой проверке подписи.

### Журнал уведомлений

Каждое входящее уведомление сохраняется целиком до разбора, вместе с заголовками и IP.
Посмотреть журнал можно в админ-панели или через `POST /webhook_events/filter`.
"""


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.env != "development")
    log = get_logger(__name__)
    log.info("app.started", env=settings.env)

    # С ENV=production небезопасные настройки не дают подняться вовсе. Вне прода запретить
    # их нельзя — иначе локальный запуск перестанет быть однокомандным, — но и промолчать
    # нельзя: сервис, выставленный наружу с ENV=test, выглядит рабочим и раздаёт подписки
    # любому. Предупреждение при старте — единственное, что тут можно сделать честно.
    unsafe = settings.unsafe_settings()
    if unsafe and settings.env != "production":
        log.warning(
            "app.unsafe_settings",
            env=settings.env,
            settings=unsafe,
            hint="Годится только для локального запуска. Наружу — только с ENV=production.",
        )
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="Оплата подписки",
        description=API_DESCRIPTION,
        version="1.0.0",
        lifespan=lifespan,
        # Схема API вместе со Swagger отдаётся, только пока это разрешено настройкой.
        # Локально она нужна: половина README предлагает отправить уведомление прямо
        # из браузера. Снаружи это карта всех ручек и заодно пример входа с логином
        # и паролем из документации — отдавать её анониму незачем.
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        openapi_tags=[
            {"name": "Вебхук банка", "description": "Приём уведомлений об оплате."},
            {"name": "Админка", "description": "Списки и разбор входящих уведомлений."},
            {"name": "Авторизация", "description": "Вход в админ-панель."},
            {"name": "Служебное", "description": "Проверки живости и готовности."},
        ],
    )

    @app.exception_handler(HTTPException)
    async def refuse_with_reason(request: Request, exc: HTTPException) -> JSONResponse:
        """Отказ 4xx в общем формате ``{"status": "error", "errors": [...]}``.

        Без этого обработчика формат ответа зависел от того, как именно отказали: 401, 404
        и 409 приходили как ``{"detail": "..."}``, а 422 и 500 — как ``{"errors": [...]}``.
        Клиенту приходилось разбирать обе формы, и панель действительно разбирала обе,
        причём одну из них — уже несуществующую.

        Заголовки исключения сохраняются: на 401 висит ``WWW-Authenticate``.
        """
        return JSONResponse(
            status_code=exc.status_code,
            content={"status": "error", "errors": [exc.detail] if exc.detail else []},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def refuse_invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        """Отказ по невалидному телу, в том же формате.

        Стандартный обработчик FastAPI вкладывает в ответ исходное значение поля, и это
        стоило дороже, чем кажется. Одинокий суррогат — валидный JSON и невалидный UTF-8:
        значение честно отбивалось валидацией, а потом отказ падал при кодировании ответа,
        и клиент получал 500 вместо 422. То есть отказ сам по себе становился поводом
        повторить запрос.

        Заодно ответ перестаёт быть эхом: возвращать отправителю его же байты незачем.
        """
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"status": "error", "errors": describe_validation_errors(exc)},
        )

    @app.middleware("http")
    async def refuse_oversized_body(request: Request, call_next):
        """Потолок размера тела для всех ручек, кроме вебхука.

        Предел был только у вебхука, внутри его собственного чтения потоком. Но открыты
        наружу и остальные: FastAPI буферизует тело целиком **до** зависимостей, то есть
        до проверки токена, и `/auth/login` с телом на двадцать мегабайт принимался
        и разбирался, а 401 отдавался уже после. Несколько таких соединений выедают память
        — ровно тот сценарий, ради которого предел заводился для вебхука.

        Вебхук исключён намеренно: у него предел свой и строже, а превышение он обязан
        сохранить в журнал и ответить 200, а не оборвать запрос кодом 413. Здесь же
        обрывать правильно: аноним, присылающий такое на служебную ручку, ответа не ждёт.

        Проверяется заголовок Content-Length. Тело без него (chunked) остаётся на совести
        сервера приложений; закрывать этот случай здесь значило бы читать поток вручную
        на каждом запросе ради сценария, которого штатные клиенты не создают.
        """
        if request.url.path != "/webhook/payment":
            declared = request.headers.get("content-length")
            if declared and declared.isdigit() and int(declared) > settings.max_body_bytes:
                return JSONResponse(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    content={"status": "error", "errors": ["body_too_large"]},
                )
        return await call_next(request)

    @app.middleware("http")
    async def attach_request_id(request: Request, call_next):
        """Сквозной идентификатор запроса.

        Попадает в каждую строку лога и возвращается в заголовке, поэтому по одному
        значению можно поднять всю историю обработки конкретного уведомления.

        Непредвиденный сбой обрабатывается здесь же, а не в ``@app.exception_handler``.
        Тот живёт снаружи всех middleware, поэтому его ответ ушёл бы без CORS-заголовков
        и без X-Request-Id — ровно в том случае, ради которого и то и другое заводилось:
        браузер показал бы «Network Error» вместо ошибки, а у банка не осталось бы
        идентификатора, с которым идти в поддержку. Контекст логирования к тому моменту
        тоже уже сброшен, и request_id пропал бы из записи о сбое.
        """
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        token = request_id_var.set(request_id)
        try:
            response = await call_next(request)
        except Exception as exc:
            # Непредвиденный сбой отдаётся как 5xx намеренно: это единственный сигнал,
            # по которому банку имеет смысл повторить уведомление.
            get_logger(__name__).error("app.unhandled_error", error=str(exc), exc_info=exc)
            response = JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={"status": "error", "errors": ["internal_error"]},
            )
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-Id"] = request_id
        return response

    # CORS регистрируется последним, то есть оказывается снаружи всех остальных.
    # Порядок важен: ответ, собранный обработчиком сбоя выше, должен пройти через него
    # и получить заголовки. Иначе браузер режет ответ до JS, и админка показывает
    # «Network Error» вместо причины — ровно в том случае, ради которого всё это писалось.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(webhook.router)
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(health.router)

    return app


app = create_app()
