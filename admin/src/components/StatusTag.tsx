import { Tag, Tooltip } from 'antd'

import type { WebhookEventStatus } from '../interfaces'

/**
 * Статусы разбора уведомления: подпись по-русски и цвет, чтобы список читался с одного взгляда.
 *
 * Единственный источник: отсюда же строятся варианты фильтра в списке. Вторым списком
 * в самой странице они разъехались бы на первом же новом статусе, и ничто бы об этом
 * не напомнило.
 */
export const EVENT_STATUSES: Record<WebhookEventStatus, { color: string; label: string; hint: string }> =
  {
    processed: {
      color: 'green',
      label: 'обработано',
      hint: 'Платёж записан, подписка продлена',
    },
    duplicate: {
      color: 'blue',
      label: 'повтор',
      hint: 'Такой payment_id уже обрабатывали, состояние не изменилось',
    },
    ignored: {
      color: 'default',
      label: 'пропущено',
      hint: 'Статус платежа не CONFIRMED, действий не требуется',
    },
    failed: {
      color: 'red',
      label: 'ошибка разбора',
      hint: 'Уведомление сохранено, но разобрать его не удалось',
    },
    unauthorized: {
      color: 'volcano',
      label: 'подпись неверна',
      hint: 'Запрос не прошёл проверку подписи и до обработки не дошёл',
    },
    received: {
      color: 'orange',
      label: 'не обработано',
      hint: 'Уведомление принято, но обработка не завершилась. Можно переобработать',
    },
  }

export const EventStatusTag: React.FC<{ value: WebhookEventStatus }> = ({ value }) => {
  const meta = EVENT_STATUSES[value] ?? { color: 'default', label: value, hint: value }
  return (
    <Tooltip title={meta.hint}>
      <Tag color={meta.color}>{meta.label}</Tag>
    </Tooltip>
  )
}

export const PaymentStatusTag: React.FC<{ value: string }> = ({ value }) => (
  <Tag color={value === 'CONFIRMED' ? 'green' : 'default'}>{value}</Tag>
)
