import { List, useTable } from '@refinedev/antd'
import { Button, Form, InputNumber, Select, Space, Table, Tag, Tooltip } from 'antd'
import dayjs from 'dayjs'

import DateField from '../../components/DateField'
import type { ISubscription } from '../../interfaces'
import { filterValues } from '../../period'

const ACTIVE_OPTIONS = [
  { value: true, label: 'действует' },
  { value: false, label: 'не действует' },
]

const STATUS_OPTIONS = [
  { value: 'active', label: 'active — обычная подписка' },
  { value: 'expired', label: 'expired — доступ отозван вручную' },
]

/** Подписка считается действующей по дате окончания, а не только по полю status. */
const isActive = (record: ISubscription) =>
  record.status === 'active' && dayjs(record.expires_at).isAfter(dayjs())

/**
 * Почему доступа нет: сам вышел срок или его отозвал человек.
 *
 * Без этого различия оба случая выглядели одинаково — «не действует», — а это разные
 * вещи: 'expired' ставится вручную при возврате, чарджбэке или бане и может стоять
 * на подписке со сроком далеко в будущем. Разобрать такой инцидент через панель,
 * не отличая отзыв от истечения, нельзя.
 */
const inactiveReason = (record: ISubscription) =>
  record.status === 'expired' ? 'доступ отозван вручную' : 'срок вышел'

export const SubscriptionsList: React.FC = () => {
  const { tableProps, searchFormProps, filters, tableQueryResult } = useTable<ISubscription>({
    resource: 'subscriptions',
    pagination: { pageSize: 20 },
    onSearch: (data) => {
      const params = data as Record<string, unknown>
      return [
        { field: 'user_id', operator: 'eq', value: params.user_id },
        { field: 'active', operator: 'eq', value: params.active },
        { field: 'status', operator: 'eq', value: params.status },
      ]
    },
  })

  // Фильтры уезжают в адресную строку и оттуда применяются к запросу, а форма про них
  // не знала: таблица выглядела отфильтрованной, поля пустыми, и следующее «Найти»
  // молча сбрасывало условие, которого не видно.
  const applied = filterValues(filters)

  return (
    <List title="Подписки">
      <Form
        {...searchFormProps}
        initialValues={{ user_id: applied.user_id, active: applied.active, status: applied.status }}
        layout="vertical"
        style={{ marginBottom: 16 }}
      >
        <Space wrap align="end">
          <Form.Item name="user_id" label="Пользователь" style={{ marginBottom: 0 }}>
            <InputNumber style={{ width: 140 }} placeholder="42" />
          </Form.Item>
          <Form.Item name="active" label="Состояние" style={{ marginBottom: 0 }}>
            <Select allowClear placeholder="любое" options={ACTIVE_OPTIONS} style={{ width: 180 }} />
          </Form.Item>
          <Form.Item name="status" label="Статус в базе" style={{ marginBottom: 0 }}>
            <Select allowClear placeholder="любой" options={STATUS_OPTIONS} style={{ width: 180 }} />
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
        scroll={{ x: 'max-content' }}
        locale={{
          emptyText: tableQueryResult.isError
            ? 'Не удалось получить подписки: проверьте, что сервис доступен'
            : 'Подписок нет',
        }}
        pagination={
          tableProps.pagination === false
            ? false
            : { ...tableProps.pagination, position: ['bottomLeft'], size: 'small' }
        }
      >
        <Table.Column<ISubscription> dataIndex="id" title="ID" width={80} />
        <Table.Column<ISubscription> dataIndex="user_id" title="Пользователь" />
        <Table.Column<ISubscription>
          title="Состояние"
          render={(_, record) =>
            isActive(record) ? (
              <Tag color="green">действует</Tag>
            ) : (
              <Tooltip title={inactiveReason(record)}>
                <Tag color="red">не действует</Tag>
              </Tooltip>
            )
          }
        />
        <Table.Column<ISubscription>
          dataIndex="status"
          title="Статус в базе"
          // Отдельно от «Состояния»: там ответ на вопрос «есть ли доступ прямо сейчас»,
          // а здесь — что записано в таблице. Разойтись они могут в обе стороны: 'active'
          // с вышедшим сроком (фонового перевода в 'expired' нет намеренно) и 'expired'
          // со сроком в будущем (доступ отозван человеком).
          render={(value: string) =>
            value === 'expired' ? (
              <Tooltip title="Доступ отозван вручную: возврат, чарджбэк или бан">
                <Tag color="volcano">expired</Tag>
              </Tooltip>
            ) : (
              <Tag color="blue">{value}</Tag>
            )
          }
        />
        <Table.Column<ISubscription>
          dataIndex="expires_at"
          title="Действует до"
          render={(value) => <DateField value={value} />}
        />
        <Table.Column<ISubscription>
          title="Осталось"
          render={(_, record) => {
            // Отозванный доступ не имеет остатка: соседняя колонка уже сказала
            // «не действует», и «60 дн.» рядом с ней — прямое противоречие в одной строке.
            if (record.status !== 'active') return <Tag color="volcano">отозвана</Tag>

            // Сравнение по моменту, а не по разнице в днях. diff(..., 'day') усекает к нулю,
            // поэтому подписка, истёкшая пару часов назад, давала days === 0 и показывалась
            // как действующая: панель утверждала бы, что доступ есть, когда его уже нет.
            const expiresAt = dayjs(record.expires_at)
            if (!expiresAt.isAfter(dayjs())) return <Tag>истекла</Tag>

            const days = expiresAt.diff(dayjs(), 'day')
            const label = days === 0 ? 'меньше суток' : `${days} дн.`
            return <Tag color={days <= 3 ? 'orange' : 'blue'}>{label}</Tag>
          }}
        />
      </Table>
    </List>
  )
}
