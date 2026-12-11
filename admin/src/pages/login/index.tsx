import { useLogin } from '@refinedev/core'
import { Button, Card, Form, Input, Layout, Typography } from 'antd'

const { Title, Text } = Typography

interface LoginForm {
  login: string
  password: string
}

/**
 * Подсказка с демонстрационными данными живёт только в дебажной сборке.
 *
 * Vite подставляет import.meta.env.DEV на этапе сборки, поэтому в продовый бандл ветка
 * не попадает вообще — её вырезает минификатор. Иначе страница входа уезжала бы в статику
 * вместе с подсказкой и заполненной формой, сообщая любому, что пробовать.
 */
const isDemo = import.meta.env.DEV

export const Login: React.FC = () => {
  const { mutate: login, isLoading } = useLogin<LoginForm>()

  return (
    <Layout style={{ minHeight: '100vh', display: 'flex', justifyContent: 'center' }}>
      <div style={{ maxWidth: 400, margin: '0 auto', width: '100%' }}>
        <Title level={3} style={{ textAlign: 'center' }}>
          Подписки
        </Title>
        <Card>
          <Form<LoginForm>
            layout="vertical"
            initialValues={isDemo ? { login: 'admin', password: 'admin' } : undefined}
            onFinish={(values) => login(values)}
          >
            <Form.Item name="login" label="Логин" rules={[{ required: true }]}>
              <Input size="large" autoComplete="username" />
            </Form.Item>
            <Form.Item name="password" label="Пароль" rules={[{ required: true }]}>
              <Input.Password size="large" autoComplete="current-password" />
            </Form.Item>
            <Button type="primary" size="large" htmlType="submit" block loading={isLoading}>
              Войти
            </Button>
          </Form>
          {isDemo && (
            <Text type="secondary" style={{ display: 'block', marginTop: 16, fontSize: 12 }}>
              Локальный запуск: логин и пароль задаются переменными ADMIN_LOGIN и ADMIN_PASSWORD, по
              умолчанию admin / admin.
            </Text>
          )}
        </Card>
      </div>
    </Layout>
  )
}
