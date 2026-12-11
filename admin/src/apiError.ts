import axios from 'axios'

/**
 * Человеческое объяснение отказа от API.
 *
 * Сервис отвечает осмысленно: 409 «Уведомление не прошло проверку подписи», 404 «Событие
 * не найдено», 422 с перечнем полей. Панель это объяснение выбрасывала и показывала
 * собственную общую фразу, то есть оператор видел «не удалось» ровно там, где ему прямо
 * сказали причину.
 *
 * Форма отказа одна на все ручки: `{ status: "error", errors: [...] }`.
 */
export const describeApiError = (error: unknown): string | undefined => {
  if (!axios.isAxiosError(error)) {
    return error instanceof Error ? error.message : undefined
  }

  if (!error.response) {
    return 'Сервис не отвечает. Проверьте, что он запущен и доступен.'
  }

  const errors = error.response.data?.errors
  if (Array.isArray(errors) && errors.length) {
    return errors.join('; ')
  }

  return `Код ответа ${error.response.status}.`
}
