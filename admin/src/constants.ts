export const TOKEN_KEY = 'subscription-payments-admin-token'
export const LOGIN_KEY = 'subscription-payments-admin-login'

// || , а не ??: при VITE_API_URL='' пустая строка не является null, и все запросы
// ушли бы относительными — то есть в статику админки вместо API.
export const API_URL: string = import.meta.env.VITE_API_URL || 'http://localhost:8000'
