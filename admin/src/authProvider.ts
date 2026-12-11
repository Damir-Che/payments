import type { AuthProvider } from '@refinedev/core'

import { describeApiError } from './apiError'
import { API_URL, LOGIN_KEY, TOKEN_KEY } from './constants'
import { httpClient } from './httpClient'

/**
 * Вход по логину и паролю, в ответ статический токен.
 *
 * Для тестового задания этого достаточно: задача авторизации здесь — не пускать посторонних
 * к списку платежей. В проде на этом месте были бы сессии, роли и права на разделы.
 */
export const authProvider: AuthProvider = {
  login: async ({ login, password }) => {
    try {
      const { data } = await httpClient.post(`${API_URL}/auth/login`, { login, password })
      localStorage.setItem(TOKEN_KEY, data.token)
      localStorage.setItem(LOGIN_KEY, data.login)
      return { success: true, redirectTo: '/webhook_events' }
    } catch (error) {
      // Причина берётся у сервера, а не подставляется одна на все случаи. «Неверный логин
      // или пароль» на недоступный API — это ложь ровно там, где человек и так в тупике:
      // сервис не поднялся, а панель уверяет, что дело в пароле.
      return {
        success: false,
        error: { name: 'Не удалось войти', message: describeApiError(error) ?? 'Неизвестная ошибка' },
      }
    }
  },

  logout: async () => {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(LOGIN_KEY)
    return { success: true, redirectTo: '/login' }
  },

  check: async () =>
    localStorage.getItem(TOKEN_KEY)
      ? { authenticated: true }
      : { authenticated: false, redirectTo: '/login' },

  onError: async (error) => {
    // Провайдер данных приводит отказ к HttpError со своим statusCode, а сетевой слой
    // может отдать сырой AxiosError. Смотреть надо оба поля: пока проверялось только
    // response.status, ветка не срабатывала никогда, и разлогин держался на жёсткой
    // перезагрузке страницы из перехватчика.
    if (error?.statusCode === 401 || error?.response?.status === 401) {
      return { logout: true, redirectTo: '/login', error }
    }
    return {}
  },

  getIdentity: async () => {
    const name = localStorage.getItem(LOGIN_KEY)
    return name ? { id: name, name } : null
  },
}
