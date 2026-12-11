import axios from 'axios'

import { LOGIN_KEY, TOKEN_KEY } from './constants'

export const httpClient = axios.create()

// Токен подставляется одним перехватчиком, чтобы про авторизацию не помнил каждый запрос.
httpClient.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY)
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// Протухший токен выкидывает на страницу входа, а не оставляет пустые таблицы без объяснений.
httpClient.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error?.response?.status === 401 && !error.config?.url?.includes('/auth/login')) {
      // Убираются оба ключа. Пока чистился только токен, имя оператора оставалось в хранилище,
      // и getIdentity после выхода продолжал отдавать его — панель показывала вошедшего
      // человека, которого уже нет.
      localStorage.removeItem(TOKEN_KEY)
      localStorage.removeItem(LOGIN_KEY)
      if (window.location.pathname !== '/login') {
        window.location.assign('/login')
      }
    }
    return Promise.reject(error)
  },
)
