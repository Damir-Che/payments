import type { DataProvider, HttpError } from '@refinedev/core'
import type { AxiosInstance } from 'axios'

import { describeApiError } from './apiError'

/**
 * Провайдер данных под конвенцию бэкенда.
 *
 * Списки берутся через POST /{resource}/filter с телом
 * `{ pagination: { page, limit }, ...фильтры }`, ответ приходит в виде
 * `{ collection: [...], pagination: { page, pages, items, limit } }`.
 *
 * POST вместо GET с query-строкой выбран потому, что фильтров много и среди них есть даты:
 * в теле запроса они остаются нормальными типами, а не строками, которые надо разбирать.
 *
 * Объявлено ровно то, что бэкенд умеет, без подмешивания стандартного REST-провайдера.
 * Иначе панель считала бы доступными `getOne`, `create`, `update`, `deleteOne` по маршрутам
 * вида `GET /payments/1`, которых не существует, и первая же страница просмотра или правки
 * получила бы 404. Отсутствующий метод честнее несуществующего маршрута: refine просто
 * не покажет действие, вместо того чтобы предложить его и сломаться.
 *
 * Единственная изменяющая операция в этом API — переобработка уведомления, и она сделана
 * отдельной кнопкой через `custom`, а не через `update`: у неё нет тела и нет ресурса,
 * который она правит.
 */
const notSupported = (action: string) => async () => {
  throw new Error(`Бэкенд не поддерживает ${action}: у ресурсов есть только списки.`)
}

/**
 * Отказ сервера в том виде, в каком его понимает refine.
 *
 * Сервис объясняет отказ словами: 422 перечисляет поля, 409 называет причину запрета.
 * Сырой AxiosError refine разобрать не может — в нём нет `statusCode`, — и показывает
 * «Error (status code: undefined)» с английским «Request failed with status code 422»,
 * то есть выбрасывает готовое объяснение и подставляет своё, ничего не значащее.
 *
 * Приведение стоит здесь, а не в каждом обработчике: тогда объяснение получают все
 * запросы панели, а не только те, где про него вспомнили.
 */
const asHttpError = (error: unknown): HttpError => ({
  message: describeApiError(error) ?? 'Неизвестная ошибка',
  statusCode: (error as { response?: { status?: number } })?.response?.status ?? 0,
})

export const buildDataProvider = (apiUrl: string, httpClient: AxiosInstance): DataProvider => ({
  getApiUrl: () => apiUrl,

  getOne: notSupported('получение одной записи'),
  create: notSupported('создание'),
  update: notSupported('изменение'),
  deleteOne: notSupported('удаление'),

  custom: async ({ url, method, payload }) => {
    try {
      const { data } = await httpClient.request({ url, method, data: payload })
      return { data }
    } catch (error) {
      throw asHttpError(error)
    }
  },

  getList: async ({ resource, pagination, filters }) => {
    const current = pagination?.current ?? 1
    const pageSize = pagination?.pageSize ?? 20

    const body: Record<string, unknown> = {
      pagination: { page: current, limit: pageSize },
    }

    filters?.forEach((filter) => {
      if (!('field' in filter)) return
      const { field, value } = filter
      // Пустые значения не отправляются: иначе очищенный фильтр превратился бы
      // в условие «поле равно пустой строке» и выдача схлопнулась бы в ноль.
      if (value === undefined || value === null || value === '') return
      body[field] = value
    })

    try {
      const { data } = await httpClient.post(`${apiUrl}/${resource}/filter`, body)
      return {
        data: data.collection,
        total: data.pagination?.items ?? data.collection.length,
      }
    } catch (error) {
      throw asHttpError(error)
    }
  },
})
