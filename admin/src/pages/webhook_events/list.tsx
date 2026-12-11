import { EyeOutlined, MoreOutlined, SearchOutlined, SyncOutlined } from '@ant-design/icons'
import { List, useTable } from '@refinedev/antd'
import { useInvalidate, useNotification } from '@refinedev/core'
import {
  App as AntdApp,
  Button,
  DatePicker,
  Descriptions,
  Drawer,
  Dropdown,
  Form,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import { useState } from 'react'

import BooleanTag from '../../components/BooleanTag'
import DateField from '../../components/DateField'
import ShortId from '../../components/ShortId'
import { EVENT_STATUSES, EventStatusTag } from '../../components/StatusTag'
import { describeApiError } from '../../apiError'
import { API_URL } from '../../constants'
import { describeEventError } from '../../eventErrors'
import { httpClient } from '../../httpClient'
import { filterValues, periodBounds, periodValue } from '../../period'
import type { IWebhookEvent } from '../../interfaces'

const { Text, Paragraph } = Typography

/**
 * Сырое тело с потолком по объёму.
 *
 * Вебхук принимает тело до мегабайта, и оно попадает в журнал целиком. Вываливать его
 * в <pre> без ограничения — это подвесить вкладку на одной записи. Начало важнее всего:
 * по нему видно, что прислал банк, а полное тело всегда можно достать из базы.
 */
const RENDER_LIMIT = 20_000

const Payload: React.FC<{ value: unknown }> = ({ value }) => {
  // Строка показывается как есть. Неразобранное тело бэкенд кладёт в журнал строкой,
  // и JSON.stringify обернул бы его в кавычки с экранированными переводами строк —
  // то есть исказил бы ровно в том случае, ради которого сюда и заглядывают.
  const text = typeof value === 'string' ? value : (JSON.stringify(value, null, 2) ?? '')
  const tooLong = text.length > RENDER_LIMIT
  return (
    <>
      <pre style={{ margin: 0, maxHeight: 320, overflow: 'auto' }}>
        {tooLong ? text.slice(0, RENDER_LIMIT) : text}
      </pre>
      {tooLong && (
        <Tag color="orange">
          показано {RENDER_LIMIT.toLocaleString('ru')} из {text.length.toLocaleString('ru')} символов
        </Tag>
      )}
    </>
  )
}

const STATUS_OPTIONS = Object.entries(EVENT_STATUSES).map(([value, meta]) => ({
  value,
  label: meta.label,
}))

/** Исход разбора по-русски: тот же словарь, что и у статусов записей в журнале. */
const RESULT_LABELS: Record<string, string> = {
  processed: 'платёж проведён, подписка продлена',
  duplicate: 'такое уведомление уже обрабатывали, ничего не изменилось',
  ignored: 'статус не CONFIRMED, действий не требуется',
  rejected: 'разобрать не удалось',
}

/**
 * Почему разбирать заново нельзя. undefined — можно.
 *
 * Тот же принцип, что и в провайдере данных: не предлагать действие, которого не будет.
 * Пункт меню, отвечающий отказом на каждое нажатие, — это поход оператора в уведомление
 * за тем, что можно показать прямо в строке.
 *
 * Решение остаётся за сервером, здесь только причины, видные из самой записи. Четвёртую —
 * «записано при выключенной проверке, а сейчас подпись требуется» — панель знать не может:
 * настройки сервера ей не видны. Такой отказ придёт с 409 и объяснением.
 */
const reprocessRefusal = (record: IWebhookEvent): string | undefined => {
  if (record.status === 'unauthorized' || record.signature_valid === false) {
    return 'Уведомление не прошло проверку подписи, разбирать его заново нельзя'
  }
  if (record.payload_cleaned) {
    return 'Тело чинили при записи: сохранённая копия отличается от присланной, и разбор провёл бы платёж под изменённым идентификатором'
  }
  return undefined
}

const ErrorList: React.FC<{ errors: string[] }> = ({ errors }) => {
  if (!errors?.length) {
    return <Text type="secondary">—</Text>
  }
  return (
    <Space direction="vertical" size={2}>
      {errors.map((raw, index) => {
        const { text, code } = describeEventError(raw)
        return (
          <Tooltip key={`${index}-${raw}`} title={`Код отметки: ${code}`}>
            <Tag color="red" style={{ whiteSpace: 'normal', maxWidth: 420 }}>
              {text}
            </Tag>
          </Tooltip>
        )
      })}
    </Space>
  )
}

export const WebhookEventsList: React.FC = () => {
  const { tableProps, searchFormProps, filters, tableQueryResult } = useTable<IWebhookEvent>({
    resource: 'webhook_events',
    pagination: { pageSize: 20 },
    onSearch: (data) => {
      const params = data as Record<string, unknown>
      const [createdFrom, createdTo] = periodBounds(params.created_at)
      return [
        { field: 'event_key', operator: 'eq', value: params.event_key },
        { field: 'status', operator: 'eq', value: params.status },
        { field: 'has_errors', operator: 'eq', value: params.has_errors },
        { field: 'created_at_from', operator: 'gte', value: createdFrom },
        { field: 'created_at_to', operator: 'lte', value: createdTo },
      ]
    },
  })

  const { modal } = AntdApp.useApp()
  const [viewing, setViewing] = useState<IWebhookEvent | null>(null)
  const [reprocessing, setReprocessing] = useState<number | null>(null)
  const invalidate = useInvalidate()
  const { open } = useNotification()

  const reprocess = async (record: IWebhookEvent) => {
    setReprocessing(record.id)
    try {
      const { data } = await httpClient.post(`${API_URL}/webhook_events/${record.id}/reprocess`, {})
      open?.({
        // 'progress' в refine — уведомление без крестика: оно висит до конца отсчёта,
        // а отсчёта здесь нет. Итог разбора — это результат, а не выполняющаяся операция.
        //
        // Красный только там, где разобрать не удалось: duplicate и ignored — штатные
        // исходы, и красить обещанное в цвет ошибки значит пугать оператора успехом.
        type: data.status === 'rejected' ? 'error' : 'success',
        message: `Результат разбора: ${RESULT_LABELS[data.status] ?? data.status}`,
        description: data.errors?.length
          ? data.errors.map((e: string) => describeEventError(e).text).join('; ')
          : undefined,
        key: `reprocess-${record.id}`,
      })
      invalidate({ resource: 'webhook_events', invalidates: ['list'] })
      // Карточка держит снимок записи и после разбора показывала бы прежний результат,
      // пустое «Разобрано» и снова активную кнопку — оператор жал бы её второй раз,
      // решив, что не сработало. Закрываем: итог уже в уведомлении, список перечитан.
      setViewing(null)
    } catch (error) {
      // Сервер объясняет отказ словами: 409 «не прошло проверку подписи», 404 «событие
      // не найдено». Показываем именно его: общая фраза «не удалось» на месте готового
      // объяснения — это лишний поход оператора в логи.
      open?.({
        type: 'error',
        message: 'Не удалось разобрать уведомление заново',
        description: describeApiError(error),
        key: `reprocess-${record.id}`,
      })
    } finally {
      setReprocessing(null)
    }
  }

  const applied = filterValues(filters)

  return (
    <List title="Журнал уведомлений от банка">
      <Form
        {...searchFormProps}
        initialValues={{
          event_key: applied.event_key,
          status: applied.status,
          has_errors: applied.has_errors,
          created_at: periodValue(applied.created_at_from, applied.created_at_to),
        }}
        layout="vertical"
        style={{ marginBottom: 16 }}
      >
        <Space wrap align="end">
          <Form.Item name="event_key" label="payment_id" style={{ marginBottom: 0 }}>
            <Input allowClear placeholder="точное совпадение" prefix={<SearchOutlined />} />
          </Form.Item>
          <Form.Item name="status" label="Результат разбора" style={{ marginBottom: 0 }}>
            <Select allowClear placeholder="любой" options={STATUS_OPTIONS} style={{ width: 200 }} />
          </Form.Item>
          {/*
            Расхождения и подмены лежат в data_errors у событий, которые сами выглядят
            благополучно: duplicate — самая многочисленная запись в журнале. Без этого
            фильтра найти их можно было только пролистав весь журнал глазами.
          */}
          <Form.Item name="has_errors" label="Отметки" style={{ marginBottom: 0 }}>
            <Select
              allowClear
              placeholder="любые"
              style={{ width: 180 }}
              options={[
                { value: true, label: 'только с отметками' },
                { value: false, label: 'только без отметок' },
              ]}
            />
          </Form.Item>
          <Form.Item name="created_at" label="Получено" style={{ marginBottom: 0 }}>
            <DatePicker.RangePicker
              allowEmpty={[true, true]}
              format="DD.MM.YYYY"
              // Короткие подписи вместо стандартных: «Начальная дата» и «Конечная дата»
              // в поле не помещаются и обрезаются многоточием.
              placeholder={['с', 'по']}
              style={{ width: 240 }}
            />
          </Form.Item>
          <Form.Item style={{ marginBottom: 0 }}>
            <Button type="primary" onClick={() => searchFormProps.form?.submit()}>
              Найти
            </Button>
          </Form.Item>
        </Space>
      </Form>

      <Table
        {...tableProps}
        rowKey="id"
        size="middle"
        // Своя горизонтальная прокрутка обязательна: без неё fixed="right" у колонки
        // действий не работает вовсе — липкие колонки в antd держатся именно на ней.
        scroll={{ x: 'max-content' }}
        // Оба тела раскрываются прямо в списке. Раньше единственной дорогой к ним была
        // кнопка с глазом в конце строки — её попросту не находили, и журнал выглядел
        // так, будто содержимого уведомлений в нём нет. Стрелка раскрытия стоит первой
        // в строке и читается без объяснений; карточка осталась для всего остального.
        expandable={{
          // Заголовок над стрелкой раскрытия. Без него столбец выглядит служебным,
          // и человек, пришедший смотреть содержимое уведомлений, не понимает, что оно
          // здесь: подписи нет, а «+» сам по себе ни о чём не говорит.
          columnTitle: 'Тело и ответ',
          columnWidth: 110,
          expandedRowRender: (record) => (
            // Ширина ограничена: таблица тянется по содержимому, и на строке с длинной
            // отметкой раскрытое тело растянулось бы на всю прокрутку — короткие строки
            // JSON в блоке на полторы тысячи пикселей читать неудобно.
            <div style={{ display: 'flex', gap: 24, flexWrap: 'wrap', maxWidth: 1100 }}>
              <div style={{ flex: '1 1 340px', minWidth: 0 }}>
                <Paragraph type="secondary" style={{ marginBottom: 4 }}>
                  Что прислал банк
                </Paragraph>
                <Payload value={record.raw_payload} />
              </div>
              <div style={{ flex: '1 1 340px', minWidth: 0 }}>
                <Paragraph type="secondary" style={{ marginBottom: 4 }}>
                  Что мы ответили
                </Paragraph>
                {/* Отсутствие ответа — это не пустой ответ, и говорить об этом надо
                    словами: строка события заводится до разбора, и такой вид означает,
                    что до ответа дело не дошло. */}
                {record.response_body == null ? (
                  <Text type="secondary">ответа нет: разбор не дошёл до конца</Text>
                ) : (
                  <Payload value={record.response_body} />
                )}
              </div>
            </div>
          ),
        }}
        locale={{
          emptyText: tableQueryResult.isError
            ? 'Не удалось получить журнал: проверьте, что сервис доступен'
            : 'Уведомлений нет',
        }}
        pagination={
          tableProps.pagination === false
            ? false
            : { ...tableProps.pagination, position: ['bottomLeft'], size: 'small' }
        }
      >
        <Table.Column<IWebhookEvent> dataIndex="id" title="ID" width={70} />
        <Table.Column<IWebhookEvent>
          dataIndex="created_at"
          title="Получено"
          render={(value) => <DateField value={value} />}
        />
        <Table.Column<IWebhookEvent>
          title="Разобрано"
          // Рядом с «Получено» намеренно: разница между отметками — первое, на что смотрят,
          // когда обработка залипла, и единственный способ увидеть повторный разбор руками.
          // Прочерк значит «ещё не разобрано», «сразу» — что разбор уложился в ту же секунду.
          render={(_, record) => (
            <DateField value={record.processed_at} relativeTo={record.created_at} />
          )}
        />
        <Table.Column<IWebhookEvent>
          dataIndex="event_key"
          title="payment_id"
          render={(value) => <ShortId value={value} length={16} />}
        />
        <Table.Column<IWebhookEvent>
          dataIndex="status"
          title="Результат"
          render={(value) => <EventStatusTag value={value} />}
        />
        {/* Подписи и сохранности тела в списке нет намеренно. Обе отвечают одно и то же
            почти в каждой строке — «не проверялась» и «совпадает», — то есть занимают
            ширину, ничего не сообщая. Исключения из обеих и так видны там, где их
            и разбирают: подделанное уведомление получает свой «Результат», а починенное
            тело гасит кнопку разбора и объясняет отказ. Сами значения остались
            в карточке уведомления. */}
        <Table.Column<IWebhookEvent>
          dataIndex="linked_payment_id"
          title="Платёж"
          render={(value) => (value ? <ShortId value={value} /> : <Text type="secondary">—</Text>)}
        />
        <Table.Column<IWebhookEvent>
          dataIndex="data_errors"
          title="Отметки"
          render={(values: string[]) => <ErrorList errors={values} />}
        />
        <Table.Column<IWebhookEvent>
          title=""
          fixed="right"
          width={100}
          render={(_, record) => {
            const refusal = reprocessRefusal(record)
            return (
              <Space size={4}>
                <Tooltip title="Посмотреть уведомление целиком">
                  <Button
                    size="small"
                    icon={<EyeOutlined />}
                    aria-label="Посмотреть уведомление"
                    onClick={() => setViewing(record)}
                  />
                </Tooltip>
                <Dropdown
                  trigger={['click']}
                  menu={{
                    items: [
                      {
                        key: 'reprocess',
                        icon: <SyncOutlined />,
                        label: 'Разобрать заново',
                        disabled: Boolean(refusal),
                      },
                    ],
                    onClick: ({ key }) => {
                      if (key !== 'reprocess' || refusal) return
                      modal.confirm({
                        title: 'Разобрать уведомление заново?',
                        content:
                          'Тело сохранено целиком, просить банк присылать повторно не нужно. ' +
                          'Если платёж уже проведён, ничего не изменится.',
                        okText: 'Разобрать',
                        cancelText: 'Отмена',
                        onOk: () => reprocess(record),
                      })
                    },
                  }}
                >
                  <Tooltip title={refusal ?? 'Действия'}>
                    <Button
                      size="small"
                      icon={<MoreOutlined />}
                      aria-label="Действия с уведомлением"
                      loading={reprocessing === record.id}
                    />
                  </Tooltip>
                </Dropdown>
              </Space>
            )
          }}
        />
      </Table>

      {/*
        Полная карточка уведомления. Раньше тело раскрывалось «плюсиком» слева — действие,
        о котором надо догадаться, и увидеть в нём можно было только payload с заголовками.
        Здесь всё, что есть у записи, включая причину, по которой разбор запрещён.
      */}
      <Drawer
        open={viewing !== null}
        onClose={() => setViewing(null)}
        width={720}
        title={viewing ? `Уведомление №${viewing.id}` : ''}
        extra={
          viewing &&
          (reprocessRefusal(viewing) ? (
            <Tooltip title={reprocessRefusal(viewing)}>
              <Button icon={<SyncOutlined />} disabled>
                Разобрать заново
              </Button>
            </Tooltip>
          ) : (
            <Popconfirm
              title="Разобрать уведомление заново?"
              description="Тело сохранено целиком, просить банк присылать повторно не нужно. Если платёж уже проведён, ничего не изменится."
              okText="Разобрать"
              cancelText="Отмена"
              onConfirm={() => reprocess(viewing)}
            >
              <Button icon={<SyncOutlined />} loading={reprocessing === viewing.id}>
                Разобрать заново
              </Button>
            </Popconfirm>
          ))
        }
      >
        {viewing && (
          <>
            <Descriptions column={2} size="small" bordered style={{ marginBottom: 16 }}>
              <Descriptions.Item label="Получено">
                <DateField value={viewing.created_at} />
              </Descriptions.Item>
              <Descriptions.Item label="Разобрано">
                <DateField value={viewing.processed_at} relativeTo={viewing.created_at} />
              </Descriptions.Item>
              <Descriptions.Item label="Результат">
                <EventStatusTag value={viewing.status} />
              </Descriptions.Item>
              <Descriptions.Item label="payment_id">
                <ShortId value={viewing.event_key} length={40} />
              </Descriptions.Item>
              <Descriptions.Item label="Подпись">
                <BooleanTag value={viewing.signature_valid} />
              </Descriptions.Item>
              <Descriptions.Item label="IP отправителя">
                {viewing.request_ip ?? <Text type="secondary">—</Text>}
              </Descriptions.Item>
              <Descriptions.Item label="Созданный платёж">
                {viewing.linked_payment_id ? (
                  <ShortId value={viewing.linked_payment_id} />
                ) : (
                  <Text type="secondary">—</Text>
                )}
              </Descriptions.Item>
              <Descriptions.Item label="Отметки" span={2}>
                <ErrorList errors={viewing.data_errors} />
              </Descriptions.Item>
            </Descriptions>

            {/* Предупреждение стоит над самим телом, а не отдельной строкой в таблице
                выше: там оно отвечало «всё в порядке» почти всегда, а здесь появляется
                только когда сохранённая копия и правда не то, что прислал банк, — то есть
                ровно там, где на неё будут смотреть. */}
            <Paragraph type="secondary" style={{ marginBottom: 4 }}>
              Тело уведомления, как его прислал банк
            </Paragraph>
            {viewing.payload_cleaned && (
              <Paragraph style={{ marginBottom: 4 }}>
                <Tag color="orange">копия починена при записи</Tag>
                <Text type="secondary">
                  в теле были символы, которых база не хранит, поэтому разобрать его заново
                  нельзя
                </Text>
              </Paragraph>
            )}
            <Payload value={viewing.raw_payload} />

            <Paragraph type="secondary" style={{ margin: '16px 0 4px' }}>
              Что мы ответили банку
            </Paragraph>
            {viewing.response_body == null ? (
              <Text type="secondary">ответа нет: разбор не дошёл до конца</Text>
            ) : (
              <Payload value={viewing.response_body} />
            )}

            <Paragraph type="secondary" style={{ margin: '16px 0 4px' }}>
              Заголовки запроса — значения, кроме безопасных, замаскированы
            </Paragraph>
            <Payload value={viewing.headers} />
          </>
        )}
      </Drawer>
    </List>
  )
}
