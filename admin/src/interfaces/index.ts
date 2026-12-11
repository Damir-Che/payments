export interface IPayment {
  id: number
  payment_id: string
  user_id: number
  amount: number
  status: string
  created_at: string
}

export interface ISubscription {
  id: number
  user_id: number
  status: string
  expires_at: string
}

export type WebhookEventStatus =
  'received' | 'processed' | 'duplicate' | 'ignored' | 'failed' | 'unauthorized'

export interface IWebhookEvent {
  id: number
  event_key: string | null
  raw_payload: unknown
  headers: Record<string, string>
  request_ip: string | null
  signature_valid: boolean | null
  /** Тело чинили при записи: Postgres не хранит нулевой байт и одиночный суррогат. */
  payload_cleaned: boolean
  /** Чем ответили банку. null — разбор не дошёл до ответа. */
  response_body: unknown | null
  status: WebhookEventStatus
  data_errors: string[]
  linked_payment_id: number | null
  processed_at: string | null
  created_at: string
}
