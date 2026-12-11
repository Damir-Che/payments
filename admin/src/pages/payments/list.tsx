import { SearchOutlined } from '@ant-design/icons'
import { List, useTable } from '@refinedev/antd'
import { Button, DatePicker, Form, Input, InputNumber, Space, Table, Typography } from 'antd'

import DateField from '../../components/DateField'
import ShortId from '../../components/ShortId'
import { PaymentStatusTag } from '../../components/StatusTag'
import type { IPayment } from '../../interfaces'
import { filterValues, periodBounds, periodValue } from '../../period'

const { Text } = Typography

// Фильтра по статусу здесь нет намеренно. В payments попадает только подтверждённый
// платёж — уведомления в прочих статусах это сообщения о ходе дела, и они целиком лежат
// в журнале, — поэтому фильтр с единственным возможным значением ничего не отбирал бы.
// Колонка при этом остаётся: она из схемы задания.

export const PaymentsList: React.FC = () => {
  const { tableProps, searchFormProps, filters, tableQueryResult } = useTable<IPayment>({
    resource: 'payments',
    pagination: { pageSize: 20 },
    onSearch: (data) => {
      const params = data as Record<string, unknown>
      const [createdFrom, createdTo] = periodBounds(params.created_at)
      return [
        { field: 'payment_id', operator: 'eq', value: params.payment_id },
        { field: 'user_id', operator: 'eq', value: params.user_id },
        { field: 'created_at_from', operator: 'gte', value: createdFrom },
        { field: 'created_at_to', operator: 'lte', value: createdTo },
      ]
    },
  })

  const applied = filterValues(filters)

  return (
    <List title="Платежи">
      <Form
        {...searchFormProps}
        initialValues={{
          payment_id: applied.payment_id,
          user_id: applied.user_id,
          created_at: periodValue(applied.created_at_from, applied.created_at_to),
        }}
        layout="vertical"
        style={{ marginBottom: 16 }}
      >
        <Space wrap align="end">
          {/* Поиск точный, а не по части строки: payment_id — ключ идемпотентности,
              и подсказка про это стоит прямо в поле, чтобы пустая выдача не выглядела
              поломкой. */}
          <Form.Item name="payment_id" label="payment_id" style={{ marginBottom: 0 }}>
            <Input allowClear placeholder="точное совпадение" prefix={<SearchOutlined />} />
          </Form.Item>
          <Form.Item name="user_id" label="Пользователь" style={{ marginBottom: 0 }}>
            <InputNumber style={{ width: 140 }} placeholder="42" />
          </Form.Item>
          <Form.Item name="created_at" label="Создан" style={{ marginBottom: 0 }}>
            <DatePicker.RangePicker
              allowEmpty={[true, true]}
              format="DD.MM.YYYY"
              // Короткие подписи вместо стандартных: «Начальная дата»/«Конечная дата»
              // не помещаются в поле и обрезаются многоточием.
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
        scroll={{ x: 'max-content' }}
        locale={{
          emptyText: tableQueryResult.isError
            ? 'Не удалось получить платежи: проверьте, что сервис доступен'
            : 'Платежей нет',
        }}
        pagination={
          tableProps.pagination === false
            ? false
            : { ...tableProps.pagination, position: ['bottomLeft'], size: 'small' }
        }
      >
        <Table.Column<IPayment> dataIndex="id" title="ID" width={80} />
        <Table.Column<IPayment>
          dataIndex="payment_id"
          title="payment_id"
          render={(value) => <ShortId value={value} length={16} />}
        />
        <Table.Column<IPayment> dataIndex="user_id" title="Пользователь" />
        <Table.Column<IPayment>
          dataIndex="amount"
          title="Сумма"
          render={(value) => (
            // Сумма показывается ровно так, как её прислал банк: единицы измерения
            // нигде не интерпретируются, поэтому и здесь не додумываются.
            <Text strong>{value}</Text>
          )}
        />
        <Table.Column<IPayment>
          dataIndex="status"
          title="Статус"
          render={(value) => <PaymentStatusTag value={value} />}
        />
        <Table.Column<IPayment>
          dataIndex="created_at"
          title="Создан"
          render={(value) => <DateField value={value} />}
        />
      </Table>
    </List>
  )
}
