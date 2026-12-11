import { Tooltip, Typography } from 'antd'
import dayjs from 'dayjs'
import 'dayjs/locale/ru'
import timezone from 'dayjs/plugin/timezone'
import utc from 'dayjs/plugin/utc'

dayjs.extend(utc)
dayjs.extend(timezone)
dayjs.locale('ru')

const { Text } = Typography

/**
 * Дата в том виде, в каком её читает человек.
 *
 * Раньше в каждой ячейке дописывался часовой пояс: «09.08.2026, 13:14 (UTC+03:00)».
 * Формально честно, читать невозможно — половина колонки занята одной и той же подписью,
 * а в журнале таких колонок две. Пояс от этого не стал понятнее: он один на всю таблицу
 * и повторяется в каждой строке.
 *
 * Поэтому пояс вынесен в шапку панели, один раз на всё, а здесь остаётся то, ради чего
 * на дату смотрят: «сегодня, 13:14» для свежих событий и обычная дата для остальных.
 * Точное значение вместе с поясом и временем UTC — в подсказке: при разборе инцидента
 * оно нужно целиком, а при беглом просмотре только мешает.
 */
const DateField: React.FC<{
  value: string | null
  /**
   * Момент, относительно которого читается эта дата.
   *
   * Нужен там, где рядом стоят две отметки — «получено» и «разобрано». В штатной работе
   * они совпадают до минуты, и вторая колонка превращалась в дословную копию первой:
   * сорок строк, в каждой одно и то же время дважды. Разница между ними важна только
   * тогда, когда она есть, поэтому мгновенный разбор так и подписывается — «сразу»,
   * а настоящее время появляется ровно в интересном случае: обработка задержалась
   * или уведомление разбирали повторно.
   */
  relativeTo?: string | null
  style?: React.CSSProperties
}> = ({ value, relativeTo, style = {} }) => {
  if (!value) {
    return <Text style={style}>—</Text>
  }

  const local = dayjs.utc(value).tz(dayjs.tz.guess())
  const now = dayjs()

  const precise = [
    `${local.format('DD.MM.YYYY HH:mm:ss')} (UTC${local.format('Z')})`,
    `${dayjs.utc(value).format('DD.MM.YYYY HH:mm:ss')} UTC`,
  ].join('\n')
  const hint = <span style={{ whiteSpace: 'pre-line' }}>{precise}</span>

  if (relativeTo && Math.abs(local.diff(dayjs.utc(relativeTo), 'second')) < 1) {
    return (
      <Tooltip title={hint}>
        <Text type="secondary" style={{ whiteSpace: 'nowrap', ...style }}>
          сразу
        </Text>
      </Tooltip>
    )
  }

  let label: string
  if (local.isSame(now, 'day')) {
    label = `сегодня, ${local.format('HH:mm')}`
  } else if (local.isSame(now.subtract(1, 'day'), 'day')) {
    label = `вчера, ${local.format('HH:mm')}`
  } else if (local.isSame(now, 'year')) {
    label = local.format('D MMMM, HH:mm')
  } else {
    label = local.format('D MMMM YYYY, HH:mm')
  }

  return (
    <Tooltip title={hint}>
      <Text style={{ whiteSpace: 'nowrap', ...style }}>{label}</Text>
    </Tooltip>
  )
}

export default DateField
