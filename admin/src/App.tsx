import {
  ApiOutlined,
  CreditCardOutlined,
  MoonOutlined,
  SafetyCertificateOutlined,
  SunOutlined,
} from '@ant-design/icons'
import '@refinedev/antd/dist/reset.css'
import { ErrorComponent, ThemedLayoutV2, ThemedTitleV2, useNotificationProvider } from '@refinedev/antd'
import { Authenticated, Refine, useGetIdentity } from '@refinedev/core'
import routerBindings, { CatchAllNavigate, NavigateToResource } from '@refinedev/react-router-v6'
import { Button, Layout, Space, Typography } from 'antd'
import dayjs from 'dayjs'
import timezone from 'dayjs/plugin/timezone'
import utc from 'dayjs/plugin/utc'
import { useContext } from 'react'
import { BrowserRouter, Outlet, Route, Routes } from 'react-router-dom'

import { authProvider } from './authProvider'
import { API_URL } from './constants'
import { ColorModeContext, ColorModeContextProvider } from './contexts/color-mode'
import { buildDataProvider } from './dataProvider'
import { httpClient } from './httpClient'
import { Login } from './pages/login'
import { PaymentsList } from './pages/payments/list'
import { SubscriptionsList } from './pages/subscriptions/list'
import { WebhookEventsList } from './pages/webhook_events/list'

// Плагины подключаются и здесь: полагаться на то, что их зарегистрировал соседний модуль,
// значит поставить работу шапки в зависимость от порядка импортов. dayjs.extend идемпотентен.
dayjs.extend(utc)
dayjs.extend(timezone)

const { Text } = Typography

/** Пояс браузера в виде «UTC+03:00, Europe/Moscow» — то, чего не хватает на скриншоте. */
const timeZoneLabel = (): string => {
  const zone = dayjs.tz.guess()
  return `UTC${dayjs().tz(zone).format('Z')}, ${zone}`
}

const Header: React.FC = () => {
  const { mode, setMode } = useContext(ColorModeContext)
  // Имя оператора выводится здесь, потому что штатную шапку refine мы заменили своей:
  // без этого authProvider.getIdentity не читал никто, и панель не показывала, под кем
  // в неё вошли.
  const { data: identity } = useGetIdentity<{ name: string }>()
  return (
    <Layout.Header
      style={{
        display: 'flex',
        justifyContent: 'flex-end',
        alignItems: 'center',
        padding: '0 24px',
        height: 64,
        backgroundColor: mode === 'light' ? '#fff' : '#141414',
      }}
    >
      <Space>
        {identity?.name && <Text strong>{identity.name}</Text>}
        {/* Часовой пояс объявлен один раз на всю панель, а не в каждой ячейке с датой:
            он одинаков для всех строк, и повторять его сорок раз на экране — значит
            прятать за ним само время. */}
        <Text type="secondary" style={{ fontSize: 12 }}>
          Время: {timeZoneLabel()}
        </Text>
        <Text type="secondary" style={{ fontSize: 12 }}>
          API: {API_URL}
        </Text>
        <Button
          type="text"
          icon={mode === 'light' ? <MoonOutlined /> : <SunOutlined />}
          onClick={setMode}
          title="Сменить тему"
        />
      </Space>
    </Layout.Header>
  )
}

export const App: React.FC = () => (
  <BrowserRouter>
    <ColorModeContextProvider>
      <Refine
        dataProvider={buildDataProvider(API_URL, httpClient)}
        authProvider={authProvider}
        routerProvider={routerBindings}
        notificationProvider={useNotificationProvider}
        resources={[
          {
            name: 'webhook_events',
            list: '/webhook_events',
            meta: { label: 'Уведомления банка', icon: <ApiOutlined /> },
          },
          {
            name: 'payments',
            list: '/payments',
            meta: { label: 'Платежи', icon: <CreditCardOutlined /> },
          },
          {
            name: 'subscriptions',
            list: '/subscriptions',
            meta: { label: 'Подписки', icon: <SafetyCertificateOutlined /> },
          },
        ]}
        // warnWhenUnsavedChanges здесь не выставлен намеренно: форм редактирования в панели
        // нет по определению — провайдер данных не объявляет ни create, ни update, — и сторож
        // несохранённых изменений сторожил бы пустоту.
        options={{ syncWithLocation: true, disableTelemetry: true }}
      >
        <Routes>
          <Route
            element={
              <Authenticated key="authenticated" fallback={<CatchAllNavigate to="/login" />}>
                <ThemedLayoutV2
                  Header={Header}
                  Title={({ collapsed }) => (
                    <ThemedTitleV2 collapsed={collapsed} text="Подписки" icon={<CreditCardOutlined />} />
                  )}
                >
                  <Outlet />
                </ThemedLayoutV2>
              </Authenticated>
            }
          >
            <Route index element={<NavigateToResource resource="webhook_events" />} />
            <Route path="/webhook_events" element={<WebhookEventsList />} />
            <Route path="/payments" element={<PaymentsList />} />
            <Route path="/subscriptions" element={<SubscriptionsList />} />
            <Route path="*" element={<ErrorComponent />} />
          </Route>

          <Route
            element={
              <Authenticated key="unauthenticated" fallback={<Outlet />}>
                <NavigateToResource resource="webhook_events" />
              </Authenticated>
            }
          >
            <Route path="/login" element={<Login />} />
          </Route>
        </Routes>
      </Refine>
    </ColorModeContextProvider>
  </BrowserRouter>
)

export default App
