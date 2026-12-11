import dayjs, { type Dayjs } from 'dayjs'

/**
 * Диапазон дат из формы и обратно.
 *
 * Живёт отдельным модулем, потому что нужен на двух страницах сразу — в платежах
 * и в журнале. Пока он стоял в каждой из них своей копией, копии уже успели разойтись
 * стилем, а следующая правка границы разошлась бы и смыслом.
 */

/** Границы периода для запроса: начало первого дня и конец последнего. */
export const periodBounds = (period: unknown): [string | undefined, string | undefined] => {
  const [from, to] = (period as [Dayjs | null, Dayjs | null] | undefined) ?? []
  return [from?.startOf('day').toISOString(), to?.endOf('day').toISOString()]
}

/**
 * Обратное преобразование: из границ запроса — в значение для поля формы.
 *
 * Нужно, чтобы после перезагрузки страницы форма показывала тот фильтр, который
 * действительно применён. Фильтры уезжают в адресную строку и оттуда применяются
 * к запросу, а форма про них не знала: таблица выглядела отфильтрованной, поля —
 * пустыми, и следующее нажатие «Найти» молча сбрасывало условие, которого не видно.
 */
export const periodValue = (from?: unknown, to?: unknown): [Dayjs | null, Dayjs | null] | undefined => {
  if (!from && !to) return undefined
  return [from ? dayjs(String(from)) : null, to ? dayjs(String(to)) : null]
}

/** Значения применённых фильтров по имени поля — тем видом, в каком их держит refine. */
export const filterValues = (filters: readonly unknown[]): Record<string, unknown> =>
  Object.fromEntries(
    filters
      .filter(
        (item): item is { field: string; value: unknown } =>
          Boolean(item) && 'field' in (item as object),
      )
      .map((item) => [item.field, item.value]),
  )
