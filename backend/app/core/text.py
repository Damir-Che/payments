"""Текст, пригодный для хранения в Postgres.

Есть два класса строк, которые JSON разрешает, а Postgres не принимает ни в ``text``,
ни в ``jsonb``:

* нулевой байт ``\\u0000`` — в Postgres строки не могут его содержать;
* одиночный суррогат вроде ``\\ud800`` — синтаксис JSON его допускает, но в UTF-8 он
  не кодируется, и драйвер падает ещё до отправки запроса.

Механизм отказа у них один, и последствия были одинаковые: вставка падала внутри записи
в журнал, банк получал 500 — единственный код, означающий «повтори», — а повтор упирался
в то же самое. Уведомление терялось целиком при списанных деньгах.

Отсюда два разных ответа на два разных вопроса:

* что положить в журнал — ``storable`` возвращает очищенную копию, потому что сохранить
  испорченное тело важнее, чем сохранить его дословно;
* можно ли это обработать — ``is_storable`` отвечает честным «нет», и уведомление
  отбивается как испорченное. Молча переписать идентификатор платежа нельзя: банк считает
  его двумя разными платежами, а мы объявили бы их одним.
"""

from __future__ import annotations

import unicodedata
from math import isfinite
from typing import Any

UNSTORABLE_TEXT_REASON = "содержит символы, которые нельзя сохранить: нулевой байт или суррогат"


def is_storable(value: str) -> bool:
    """Примет ли Postgres эту строку как есть."""
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def storable(value: Any, *, max_depth: int) -> Any:
    """Копия значения, которую база гарантированно примет.

    Обходит вложенные структуры до ``max_depth``. Глубже не идёт и подставляет заглушку:
    рекурсия по чужому телу — это стек, которым распоряжается отправитель, и несколько
    килобайт вида ``[[[[...`` кончают его задолго до того, как кончится лимит объёма.
    """
    if max_depth <= 0:
        return "<слишком глубокая вложенность>"

    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", errors="replace").decode("utf-8")
    if isinstance(value, float) and not isfinite(value):
        # NaN и бесконечности разбор уже не пропускает, но проверка стоит и здесь:
        # это последний рубеж перед jsonb, а цена ошибки — потерянное уведомление.
        return str(value)
    if isinstance(value, dict):
        return {
            storable(key, max_depth=max_depth - 1): storable(item, max_depth=max_depth - 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [storable(item, max_depth=max_depth - 1) for item in value]
    return value


def depth_of(value: Any, *, limit: int) -> int:
    """Глубина вложенности, но не больше ``limit``.

    Считается итеративно и с потолком: рекурсивный обход ради измерения глубины упал бы
    ровно на тех телах, которые нужно распознать.
    """
    deepest = 0
    stack = [(value, 1)]
    while stack:
        current, level = stack.pop()
        if level > deepest:
            deepest = level
        if level >= limit:
            return limit
        if isinstance(current, dict):
            stack.extend((item, level + 1) for item in current.values())
        elif isinstance(current, list):
            stack.extend((item, level + 1) for item in current)
    return deepest


def canonical_key(value: str) -> str:
    """Единственное написание идентификатора: без краевых пробелов, в форме NFC.

    Сравнение в базе идёт побайтово, поэтому «abc-123 » и «abc-123» — два разных платежа,
    а «café-1» существует в двух неразличимых на экране написаниях: с готовой буквой é
    и с обычной e плюс отдельный знак ударения.

    Живёт здесь, а не рядом с одним из двух вызывающих, потому что вызывающих ровно два
    и написание у них обязано совпадать: схема приводит ключ платежа, роутер — ключ поиска
    в журнале. Разъедься они, и уведомление перестало бы находиться в панели по тому самому
    идентификатору, под которым прошёл платёж.

    Отказ по непечатаемым символам сюда не входит намеренно: это решение, а не приведение
    формы, и принимает его только схема. Ключ журнала пишется даже у отбитого уведомления —
    иначе искать его было бы нечем.
    """
    return unicodedata.normalize("NFC", value.strip())
