#!/usr/bin/env bash
#
# Наглядная проверка требований 2 и 3 задания.
#
# Скрипт отправляет одно и то же уведомление три раза подряд, потом отправляет уведомление
# с новым payment_id, а в конце показывает, что записалось в базу. Смотреть нужно на две вещи:
# статус ответа и дату окончания подписки.
#
# Запуск: bash scripts/demo_webhook.sh [базовый_адрес]
# Через bash, а не напрямую: часть распаковщиков zip не восстанавливает бит исполнения.

set -euo pipefail

API="${1:-http://localhost:8000}"
# Учётные данные админки берутся из окружения: в файле их держать незачем, а локально
# работают значения по умолчанию из .env.example.
ADMIN_LOGIN="${ADMIN_LOGIN:-admin}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-admin}"
# К секундам добавлен номер процесса. Одной метки времени мало: на localhost скрипт
# успевает отработать быстрее секунды, и два запуска подряд — а README предлагает и
# ./scripts/demo_webhook.sh, и make demo — получали один и тот же payment_id. Второй
# прогон честно отвечал duplicate там, где сценарий ждёт processed, и падал на ровном
# месте. Ложное падение демонстрации хуже отсутствующей демонстрации.
PAYMENT_ID="demo-$(date +%s)-$$"
USER_ID=42

bold() { printf '\033[1m%s\033[0m\n' "$1"; }
dim() { printf '\033[2m%s\033[0m\n' "$1"; }

FAILURES=0

# Скрипт не только показывает, но и проверяет. Раньше он печатал ответы и завершался
# успехом при любом из них — включая 500, потому что curl без -f считает ошибку сервера
# нормальным ответом. В CI такой шаг назывался «прогнать сценарий из задания» и не мог
# упасть ни при каких обстоятельствах, то есть создавал видимость проверки.
expect() {
    local what="$1" expected="$2" actual="$3"
    if [ "$expected" = "$actual" ]; then
        printf '   \033[32m✓\033[0m %s: %s\n' "$what" "$actual"
    else
        printf '   \033[31m✗\033[0m %s: ожидалось %s, получено %s\n' "$what" "$expected" "$actual"
        FAILURES=$((FAILURES + 1))
    fi
}

# Значение строкового поля из ответа. jq здесь не требуется: скрипт должен работать
# на машине, где только что закончился docker compose up.
#
# Берётся первое вхождение ключа, а не последнее. Через sed с жадным «.*» получалось
# именно последнее: в ответе `{"status":"processed","raw":{"status":"CONFIRMED"}}`
# запрос статуса возвращал бы CONFIRMED. Сейчас ответы плоские, но проверка, которая
# сломается от одного вложенного поля, — это отложенная ложная тревога.
# `|| true` обязателен: под `set -o pipefail` grep без совпадений роняет весь конвейер,
# и присваивание падало вместе со скриптом — до проверки на пустое значение дело
# не доходило никогда. Отсутствие поля обязано быть внятным отказом, а не обрывом.
field() { grep -o "\"$2\":\"[^\"]*\"" <<<"$1" | head -1 | sed 's/.*":"//; s/"$//' || true; }

# Значение, которого в ответе быть обязано. Пустая строка означает, что поле пропало
# или пришло как null, и сравнивать его с чем бы то ни было бессмысленно: два пустых
# значения совпадают, и проверка «дата не сдвинулась» проходила бы на пустоте.
required() {
    local what="$1" value="$2"
    if [ -z "$value" ]; then
        printf '   \033[31m✗\033[0m %s: поле отсутствует в ответе\n' "$what"
        FAILURES=$((FAILURES + 1))
        return 1
    fi
    return 0
}

send() {
    local payment_id="$1" status="${2:-CONFIRMED}"
    curl -sS -X POST "$API/webhook/payment" \
        -H 'Content-Type: application/json' \
        -d "{\"payment_id\":\"$payment_id\",\"user_id\":$USER_ID,\"amount\":4900,\"status\":\"$status\"}"
}

echo
bold "Проверяю, что сервис поднят: $API"
if ! curl -sSf "$API/health" >/dev/null; then
    echo "Сервис недоступен. Сначала выполните: make up"
    exit 1
fi
dim "готово"

echo
bold "1. Одно и то же уведомление три раза подряд (payment_id: $PAYMENT_ID)"
dim "   Ожидается: processed, затем duplicate, duplicate. Дата окончания подписки не меняется."
echo
FIRST=$(send "$PAYMENT_ID")
expect "первая доставка" "processed" "$(field "$FIRST" status)"
EXPIRES=$(field "$FIRST" subscription_expires_at)
required "дата окончания получена" "$EXPIRES"

for attempt in 2 3; do
    ANSWER=$(send "$PAYMENT_ID")
    REPEATED=$(field "$ANSWER" subscription_expires_at)
    expect "доставка $attempt" "duplicate" "$(field "$ANSWER" status)"
    # Сравнение имеет смысл, только когда обе даты на месте: иначе исчезновение поля
    # из ответа выглядело бы как «дата не сдвинулась», и главное утверждение задания
    # перестало бы проверяться молча.
    required "дата окончания в повторе $attempt" "$REPEATED" &&
        expect "дата окончания не сдвинулась" "$EXPIRES" "$REPEATED"
done

echo
bold "2. Уведомление с новым payment_id"
dim "   Ожидается: processed, срок сдвигается ещё на 30 дней от предыдущей даты,"
dim "   а не от сегодняшнего дня. Оплаченные дни не сгорают."
echo
SECOND=$(send "${PAYMENT_ID}-second")
expect "новый платёж проведён" "processed" "$(field "$SECOND" status)"
NEXT=$(field "$SECOND" subscription_expires_at)
if [[ "$NEXT" > "$EXPIRES" ]]; then
    printf '   \033[32m✓\033[0m срок продлён: %s → %s\n' "$EXPIRES" "$NEXT"
else
    printf '   \033[31m✗\033[0m срок не продлён: было %s, стало %s\n' "$EXPIRES" "$NEXT"
    FAILURES=$((FAILURES + 1))
fi

echo
bold "3. Уведомление со статусом, отличным от CONFIRMED"
dim "   Ожидается: ignored. Платёж не создаётся, подписка не трогается."
echo
expect "статус PENDING" "ignored" "$(field "$(send "${PAYMENT_ID}-pending" PENDING)" status)"

echo
bold "4. Уведомление про несуществующего пользователя"
dim "   Ожидается: 200 и rejected. Банку ошибку не отдаём, но событие сохраняем"
dim "   и помечаем — разобрать можно вручную из админки."
echo
GHOST=$(curl -sS -X POST "$API/webhook/payment" -H 'Content-Type: application/json' \
    -w '\n%{http_code}' \
    -d "{\"payment_id\":\"${PAYMENT_ID}-ghost\",\"user_id\":999999,\"amount\":4900,\"status\":\"CONFIRMED\"}")
# Код ответа здесь проверяется наравне с телом: заголовок раздела обещает именно 200,
# и весь смысл решения в том, что банку не отдаётся ошибка. Тело с «rejected» пришло бы
# и вместе с 4xx, то есть проверка тела одна подтверждала бы только половину обещания.
expect "код ответа" "200" "$(tail -n1 <<<"$GHOST")"
expect "неизвестный пользователь" "rejected" "$(field "$(sed '$d' <<<"$GHOST")" status)"

echo
bold "5. Что осталось в журнале уведомлений"
dim "   Каждое обращение сохранено целиком, независимо от исхода."
echo
TOKEN=$(curl -sS -X POST "$API/auth/login" -H 'Content-Type: application/json' \
    -d "{\"login\":\"$ADMIN_LOGIN\",\"password\":\"$ADMIN_PASSWORD\"}" | sed -n 's/.*"token":"\([^"]*\)".*/\1/p')
if [ -z "$TOKEN" ]; then
    echo "   Не удалось войти в админ-API под $ADMIN_LOGIN. Задайте ADMIN_LOGIN и ADMIN_PASSWORD."
    FAILURES=$((FAILURES + 1))
else
    # Раздел не только печатает, но и проверяет: README обещает это про весь скрипт,
    # и шаг CI на него опирается. Уведомление про несуществующего пользователя обязано
    # лежать в журнале со статусом failed — то есть факт обращения сохранён, как заявлено.
    #
    # Условие задаётся фильтром, а не разбором ответа: в записи журнала лежит сырое тело
    # банка, и в нём есть собственное поле status. Любой поиск «первого status» в такой
    # структуре найдёт CONFIRMED из тела, а не исход разбора. Считаем то, что сервер
    # посчитал сам, — счётчик найденных записей однозначен.
    FOUND=$(curl -sS -X POST "$API/webhook_events/filter" \
        -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
        -d "{\"event_key\":\"${PAYMENT_ID}-ghost\",\"status\":\"failed\"}")
    expect "уведомление сохранено в журнале как failed" "1" \
        "$(grep -o '\"items\":[0-9]*' <<<"$FOUND" | head -1 | sed 's/.*://' || true)"

    curl -sS -X POST "$API/webhook_events/filter" \
        -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
        -d '{"pagination":{"page":1,"limit":5}}' \
        | { command -v jq >/dev/null 2>&1 \
            && jq -r '.collection[] | "   \(.id)\t\(.status)\t\(.event_key // "—")"' \
            || cat; }
fi

echo
if [ "$FAILURES" -eq 0 ]; then
    bold "Все проверки прошли."
else
    printf '\033[31mПроверок не прошло: %s\033[0m\n' "$FAILURES"
    exit 1
fi
[ "$API" = "http://localhost:8000" ] && dim "Полная картина — в админке на http://localhost:5173"
echo
