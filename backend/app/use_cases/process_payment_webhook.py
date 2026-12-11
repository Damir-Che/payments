"""Обработка подтверждённого платежа.

Здесь живёт всё принятое решение по требованиям 1–3 задания, поэтому логика собрана
в одном читаемом методе, а не размазана по слоям.

Главное свойство: запись платежа, продление подписки и отметка о разборе уведомления
происходят в одной транзакции. Падение до коммита не оставляет следов, и банк, повторив
уведомление, доведёт дело до конца. Падение после коммита ничего не ломает: всё уже на месте.

Отсюда следует, что состояние «деньги есть, доступа нет» не может возникнуть по вине
приложения. Это не то же самое, что «не может возникнуть вообще»: строку подписки можно
удалить в обход сервиса — руками, частичным восстановлением из бэкапа, стиранием данных
по требованию пользователя. Ключ идемпотентности защищает строку платежа, а доступ живёт
в другой таблице, поэтому повтор от банка такое состояние не чинит. Раз починить его
автоматически нельзя, оно хотя бы обнаруживается и попадает в журнал — см. ветку повтора.

Транзакция открывается один раз, в ``_process``, и всё её содержимое видно там сверху вниз,
без прыжков по методам: главный путь платежа должен читаться подряд. Остальное вынесено
и вызывается изнутри этой же транзакции — ``_duplicate`` разбирает повтор, ``_journal``
снимает повтор одинаковой отметки из каждой ветки, а ``mismatches``, ``unknown_status_note``
и ``reversal_note`` отвечают на отдельные вопросы о содержимом и к базе не обращаются
вовсе. Снаружи транзакции живёт только ``call``: он разбирается с отказом базы, и там
своя, вторая транзакция.
"""

from __future__ import annotations

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import is_permanent_data_error, transaction
from app.core.logging import get_logger
from app.core.payment_status import CONFIRMED_STATUS, KNOWN_STATUSES, REVERSAL_STATUSES
from app.core.result import ResultCode, WebhookOutcome
from app.models import EventStatus
from app.repositories import (
    PaymentRepository,
    SubscriptionRepository,
    UserRepository,
    WebhookEventRepository,
)
from app.repositories.payment_repository import StoredPayment
from app.schemas.webhook import PaymentWebhookRequest, PaymentWebhookResponse

log = get_logger(__name__)

# Что мы ответили банку -> как это выглядит в журнале. Словари раздельные намеренно:
# журнал описывает состояние записи, ответ описывает исход для банка. Совпадают они
# не везде — отказ разбора банк видит как rejected, а в журнале он лежит как failed,
# рядом с битым payload, потому что руками разбирают оба случая одинаково.
# Соответствие выражено кодом и живёт в одном месте: договорённость, воспроизводимая
# вручную в каждой ветке, разъезжается на первой же правке.
JOURNAL_STATUS = {
    ResultCode.PROCESSED: EventStatus.PROCESSED,
    ResultCode.DUPLICATE: EventStatus.DUPLICATE,
    ResultCode.IGNORED: EventStatus.IGNORED,
    ResultCode.REJECTED: EventStatus.FAILED,
}

# Отметка о том, что платёж есть, а подписки у его владельца нет. Изнутри приложения
# это состояние недостижимо, снаружи — вполне: ручное удаление, частичное восстановление
# из бэкапа, стирание по требованию пользователя.
MISSING_SUBSCRIPTION = "subscription_missing_for_paid_user"

# Отметка о том, что платёж вернул доступ, отозванный человеком. Наружу не уходит:
# это сведения о нашем внутреннем решении, а ручка открыта без аутентификации.
REVOKED_REACTIVATED = "revoked_subscription_reactivated"

# Повтор по платежу, доступ за который отозван. Тоже только в журнал.
REVOKED_ACCESS = "subscription_revoked"


def unknown_status_note(status: str) -> str | None:
    """Слово, которого нет в словаре банка.

    Такой статус уходит в «действий не требуется» с кодом 200: банк не повторит, а мы
    не поймём, что интеграция разошлась. Отметка — единственный способ это заметить.

    Отделено от остальных отметок, потому что уходит не только в журнал, но и в ответ:
    это сведения о собственном сообщении отправителя, и раскрывать ими нечего.
    """
    return None if status in KNOWN_STATUSES else f"unknown_status: {status}"


def reversal_note(paid: bool, status: str) -> str | None:
    """Возврат или отмена платежа, который мы уже провели.

    Подписка остаётся оплаченной, а денег за неё нет. Возвраты в этой версии
    не обрабатываются — правило «сколько дней снимать» это бизнес-решение, — но заметить
    их можно только здесь, и наружу такая отметка не уходит: ручка открыта без
    аутентификации, и по ответу нельзя выяснять, какие платежи у нас есть.
    """
    return f"payment_reversed_by_bank: {status}" if paid and status in REVERSAL_STATUSES else None


def mismatches(stored: StoredPayment, request: PaymentWebhookRequest) -> list[str]:
    """Чем уведомление расходится с уже записанным платежом.

    ``ON CONFLICT DO NOTHING`` схлопывает по ключу и содержимое не сверяет. Без этой
    проверки повтор с подменёнными пользователем и суммой неотличим от честного: тот же
    ответ, ни следа в журнале. Ключ идемпотентности превращался бы в способ подсунуть
    что угодно под уже принятым идентификатором.

    Расхождение не меняет записанный платёж — он неизменяемый. Оно идёт в журнал и в лог,
    потому что это повод разбираться руками, а не повод переписать историю. Наружу
    подробности не уходят: ответ на неаутентифицированный запрос не должен рассказывать
    о чужих платежах.

    Каждая строка начинается с машиночитаемого кода: по текстовому полю в журнале иначе
    нельзя ни отфильтровать, ни посчитать статистику.

    Статус в сверку не входит: один и тот же payment_id живёт у банка целой цепочкой —
    AUTHORIZED, потом CONFIRMED, потом REFUNDED, — и на каждом законном переходе детектор
    подмены кричал бы о подделке. Сигнал, срабатывающий в штатном режиме, перестаёт быть
    сигналом. Смена статуса разбирается отдельно, в ``reversal_note``, где у неё есть имя:
    возврат — это возврат, а не расхождение с записанным платежом.
    """
    return [
        f"{field}_mismatch: сохранено {was}, прислано {now}"
        for field, was, now in (
            ("user_id", stored.user_id, request.user_id),
            ("amount", stored.amount, request.amount),
        )
        if was != now
    ]


class ProcessPaymentWebhook:
    def __init__(self, session: AsyncSession, *, period_days: int) -> None:
        self.session = session
        self.period_days = period_days
        self.users = UserRepository(session)
        self.payments = PaymentRepository(session)
        self.subscriptions = SubscriptionRepository(session)
        self.events = WebhookEventRepository(session)

    async def call(self, *, event_id: int, request: PaymentWebhookRequest) -> WebhookOutcome:
        """Обработать уведомление, не превращая отказ базы в требование повторить запрос.

        Схема отбивает значения, которые база заведомо не примет, но перечислить все
        такие случаи заранее нельзя. Если отказ всё же случился, повторять уведомление
        бессмысленно: данные не пройдут ни в этот раз, ни в сотый. Поэтому ответ —
        rejected, а не 5xx, иначе банк уходит в бесконечный ретрай, а журнал растёт.

        Различать приходится два вида отказов, и путать их дорого в обе стороны.
        «База не приняла это значение» — постоянный отказ, повтор не поможет никогда.
        Обрыв соединения или недоступность базы — временный, и там повтор как раз нужен,
        поэтому наружу должен уйти 5xx.

        Классифицируется это через ``is_permanent_data_error``: тип исключения на верхнем
        уровне для такого решения не годится, диалект asyncpg заворачивает всё в общий
        ``DBAPIError``. Сомнительный случай считается временным: лишний ретрай дешевле
        потерянного платежа.
        """
        try:
            return await self._process(event_id=event_id, request=request)
        except DBAPIError as exc:
            if not is_permanent_data_error(exc):
                raise
            log.error(
                "webhook.rejected_by_database",
                payment_id=request.payment_id,
                error=str(exc.orig or exc),
            )
            # Транзакция выше уже откатилась, отметка ставится своей.
            async with transaction(self.session):
                return await self._journal(
                    event_id,
                    WebhookOutcome(
                        ResultCode.REJECTED,
                        payment_id=request.payment_id,
                        errors=("payload_rejected_by_database",),
                    ),
                )

    async def _process(self, *, event_id: int, request: PaymentWebhookRequest) -> WebhookOutcome:
        async with transaction(self.session):
            # Статус проверяется первым: если это не подтверждение, подписку не трогаем.
            if request.status != CONFIRMED_STATUS:
                # Но расхождение с уже принятым платежом фиксируем и здесь. Иначе подмена
                # user_id и суммы под известным payment_id проходит бесследно: достаточно
                # поставить любой статус кроме CONFIRMED, и сверка ниже просто не выполнится.
                stored = await self.payments.stored(request.payment_id)
                unknown = unknown_status_note(request.status)
                notes = [
                    *(mismatches(stored, request) if stored else []),
                    *filter(None, (unknown, reversal_note(stored is not None, request.status))),
                ]
                if notes:
                    log.warning(
                        "webhook.ignored_mismatch",
                        payment_id=request.payment_id,
                        status=request.status,
                        notes=notes,
                    )
                else:
                    log.info("webhook.ignored", payment_id=request.payment_id, status=request.status)
                return await self._journal(
                    event_id,
                    WebhookOutcome(
                        ResultCode.IGNORED,
                        payment_id=request.payment_id,
                        errors=(unknown,) if unknown else (),
                    ),
                    data_errors=notes,
                )

            # Идемпотентность проверяется до существования пользователя, и порядок здесь
            # принципиален. В обратном порядке известный payment_id с несуществующим user_id
            # уходил бы в user_not_found: ответ различал бы заведённого пользователя
            # и незаведённого, давая бесплатный перебор без побочных эффектов, а подмена
            # под уже принятым идентификатором не попадала бы в журнал — сверка ниже
            # до неё просто не дошла бы.
            #
            # Платёж уже записан: чей user_id прислали в повторе, для исхода не важно.
            stored = await self.payments.stored(request.payment_id)
            if stored is not None:
                return await self._duplicate(event_id, stored, request)

            if not await self.users.exists(request.user_id):
                log.warning(
                    "webhook.user_not_found",
                    payment_id=request.payment_id,
                    user_id=request.user_id,
                )
                return await self._journal(
                    event_id,
                    WebhookOutcome(
                        ResultCode.REJECTED,
                        payment_id=request.payment_id,
                        errors=("user_not_found",),
                    ),
                )

            payment_row_id = await self.payments.insert_if_absent(
                payment_id=request.payment_id,
                user_id=request.user_id,
                amount=request.amount,
            )

            # Строки не вернулось — платёж успели создать между нашей проверкой выше
            # и этой вставкой. Проверка была ускорением, а решение принимает база
            # на уникальном индексе: окна, в котором два повтора создали бы два платежа,
            # не существует.
            if payment_row_id is None:
                raced = await self.payments.stored(request.payment_id)
                if raced is not None:
                    return await self._duplicate(event_id, raced, request)
                # А здесь база сказала «такой платёж уже есть», и тут же — «нет такого
                # платежа». Объяснения этому у нас нет, поэтому единственный безопасный
                # ответ — отказ: провалившись дальше, мы продлили бы подписку на тридцать
                # дней за платёж, которого не существует.
                log.error("webhook.payment_vanished_after_conflict", payment_id=request.payment_id)
                return await self._journal(
                    event_id,
                    WebhookOutcome(
                        ResultCode.REJECTED,
                        payment_id=request.payment_id,
                        errors=("payment_vanished_after_conflict",),
                    ),
                )

            extension = await self.subscriptions.activate_or_extend(
                user_id=request.user_id, period_days=self.period_days
            )
            log.info(
                "webhook.processed",
                payment_id=request.payment_id,
                user_id=request.user_id,
                amount=request.amount,
                expires_at=extension.expires_at.isoformat(),
            )

            # Отзыв доступа, снятый платежом, — событие для человека, а не рядовое продление.
            # Статус 'expired' ставит оператор при возврате, чарджбэке или бане, и очередная
            # оплата возвращает доступ молча: в журнале обычная строка «обработано», по
            # которой не видно, что решение человека только что отменили.
            notes = []
            if extension.revoked_before:
                log.warning(
                    "webhook.revoked_subscription_reactivated",
                    payment_id=request.payment_id,
                    user_id=request.user_id,
                )
                notes.append(REVOKED_REACTIVATED)

            return await self._journal(
                event_id,
                WebhookOutcome(
                    ResultCode.PROCESSED,
                    payment_id=request.payment_id,
                    expires_at=extension.expires_at,
                ),
                linked_payment_id=payment_row_id,
                data_errors=notes,
            )

    async def _duplicate(
        self, event_id: int, stored: StoredPayment, request: PaymentWebhookRequest
    ) -> WebhookOutcome:
        """Уведомление про платёж, который уже записан.

        Ничего не меняем: платёж неизменяемый, подписка не двигается. Но повтор обязан
        совпадать с тем, что уже принято, — если не совпадает, это либо ошибка на стороне
        банка, либо подделка под известный идентификатор. Ответ от этого не меняется,
        а расхождение идёт в журнал: иначе подмена неотличима от честного повтора.
        """
        differences = mismatches(stored, request)
        if differences:
            log.warning(
                "webhook.duplicate_mismatch",
                payment_id=request.payment_id,
                differences=differences,
            )
        else:
            log.info("webhook.duplicate", payment_id=request.payment_id)

        # Состояние доступа берётся по владельцу записанного платежа, а не по user_id
        # из запроса. Иначе ответ становится справочником: под одним известным payment_id
        # перебором user_id вычитываются и список существующих людей, и срок подписки каждого.
        access = await self.subscriptions.current_access(stored.user_id)

        # Платёж есть, подписки нет — то самое состояние, которого не должно быть.
        # Изнутри приложения оно недостижимо: транзакция одна на обе записи. Снаружи —
        # вполне: ручное удаление, частичное восстановление из бэкапа, стирание по
        # требованию пользователя. Автоматически не чиним (выдать сегодняшние 30 дней
        # за платёж полугодовой давности — решение человека), но и не делаем вид,
        # что всё в порядке: признак уже вычислен здесь, выбрасывать его странно.
        if access is None:
            log.error(
                "webhook.paid_without_subscription",
                payment_id=request.payment_id,
                user_id=stored.user_id,
            )
            differences = [*differences, MISSING_SUBSCRIPTION]
        elif access.revoked:
            # Доступ погашен человеком — возврат, чарджбэк, бан. Срок при этом может стоять
            # далеко в будущем, и отдать его значило бы сказать «открыт до такого-то числа»
            # про подписку, которую только что закрыли. Наружу уходит пустая дата, разбор
            # остаётся в журнале: чужое решение мы не комментируем отправителю.
            log.warning(
                "webhook.duplicate_for_revoked_subscription",
                payment_id=request.payment_id,
                user_id=stored.user_id,
            )
            differences = [*differences, REVOKED_ACCESS]

        return await self._journal(
            event_id,
            WebhookOutcome(
                ResultCode.DUPLICATE,
                payment_id=request.payment_id,
                expires_at=access.expires_at if access and not access.revoked else None,
                # Единственное расхождение, о котором говорим и наружу. Оно ничего
                # не выдаёт: спросивший про этот платёж и так получает дату подписки,
                # а здесь её просто нет. Молчать же нельзя — ответ «duplicate, ошибок нет,
                # дата null» ничем не отличается от нормального повтора, и авария,
                # при которой деньги заплачены, а доступа нет, выглядит как штатная работа.
                errors=(MISSING_SUBSCRIPTION,) if access is None else (),
            ),
            data_errors=differences,
        )

    async def _journal(
        self,
        event_id: int,
        outcome: WebhookOutcome,
        *,
        linked_payment_id: int | None = None,
        data_errors: list[str] | None = None,
    ) -> WebhookOutcome:
        """Отметить в журнале, чем кончилось, и вернуть исход.

        Каждая ветка выше заканчивалась одинаковой тройкой «отметить, залогировать,
        вернуть», отличавшейся только константами. Здесь остаётся одна ответственность:
        сохранить исход. Логи разошлись по веткам — у них разные поля, и сводить их
        к общему знаменателю значило бы обеднить.

        ``data_errors`` нужен там, где в журнал идёт больше, чем в ответ: подробности
        расхождения полезны оператору и не должны уходить отправителю. Имя одно и то же
        на всю цепочку — параметр, колонка, поле в админке, — чтобы читателю не приходилось
        держать в голове словарь синонимов.

        Список пишется всегда, в том числе пустой: пустой список означает «ошибок нет»,
        а не «не трогай поле». Иначе успешная переобработка оставляла бы на событии ошибку,
        которой больше нет — платёж проведён, а рядом висит user_not_found.
        """
        written = await self.events.mark(
            event_id,
            status=JOURNAL_STATUS[outcome.code],
            event_key=outcome.payment_id,
            data_errors=data_errors if data_errors is not None else list(outcome.errors),
            linked_payment_id=linked_payment_id,
            # Ответ строится тем же переводчиком, что и настоящий ответ ручки. Собрать его
            # здесь своими руками значило бы завести вторую версию формата, которая
            # разойдётся с первой: журнал утверждал бы про ответ то, чего банк не видел.
            response_body=PaymentWebhookResponse.from_outcome(outcome, event_id=event_id).model_dump(
                mode="json"
            ),
        )
        if not written:
            # Событие уже помечено processed, и переписывать историю мы не станем.
            # Но исход тогда нигде не сохраняется, а среди таких исходов бывает
            # «платёж есть, подписки нет» — молчать о нём нельзя.
            log.warning(
                "webhook.journal_entry_kept_as_is",
                event_id=event_id,
                would_be=outcome.code.value,
                errors=data_errors if data_errors is not None else list(outcome.errors),
            )
        return outcome
