import type { components, paths } from './contract'

export type Schema<K extends keyof components['schemas']> = components['schemas'][K]
type Route = Extract<keyof paths, `/api/v1/${string}`>
type Operation<P extends Route, M extends keyof paths[P]> = NonNullable<paths[P][M]>
type Result<T> = T extends { responses: infer R }
  ? { [K in keyof R]: K extends 200 | 201 | 202 ? R[K] extends { content: { 'application/json': infer V } } ? V : never : never }[keyof R]
  : never
type Options<T> = {
  params?: T extends { parameters: { path: infer P } } ? P : never
  query?: T extends { parameters: { query?: infer Q } } ? Q : never
  signal?: AbortSignal
} & (T extends { requestBody: { content: { 'application/json': infer B } } }
  ? { body: B } : T extends { requestBody?: { content: { 'application/json': infer B } } }
    ? { body?: B } : { body?: T extends { requestBody: { content: { 'multipart/form-data': unknown } } } ? FormData : never })

export class ApiError extends Error {
  constructor(readonly status: number, readonly requestId?: string, message?: string, readonly code?: string) {
    super(message || (status === 403 ? 'Недостаточно прав для этой операции.'
      : status === 401 ? 'Сессия завершилась. Войдите в кабинет снова.'
      : status === 409 ? 'Состояние изменилось или операция пока недоступна. Обновите данные.'
      : status === 422 ? 'Сервер отклонил данные. Проверьте значения полей.'
      : status === 413 ? 'Размер файлов превышает ограничение сервера.'
      : 'Не удалось выполнить запрос.'))
  }
}

export async function api<P extends Route, M extends keyof paths[P] & string>(
  route: P, method: M, options: Options<Operation<P, M>>,
): Promise<Result<Operation<P, M>>> {
  const params = (options.params ?? {}) as Record<string, string>
  const path = route.replace(/\{(\w+)\}/g, (_, key: string) => encodeURIComponent(params[key]))
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(options.query ?? {})) {
    if (value != null) query.set(key, String(value))
  }
  const multipart = options.body instanceof FormData
  const deadline = AbortSignal.timeout(45_000)
  const response = await fetch(query.size ? `${path}?${query}` : path, {
    method: method.toUpperCase(),
    credentials: 'same-origin',
    signal: options.signal ? AbortSignal.any([options.signal, deadline]) : deadline,
    headers: options.body && !multipart ? { 'Content-Type': 'application/json' } : undefined,
    body: multipart ? options.body as FormData : JSON.stringify(options.body),
  })
  if (!response.ok) {
    const error = await response.json().catch(() => undefined)
    const details = error?.error ?? error
    const message = details?.message
    throw new ApiError(response.status, response.headers.get('x-request-id') ?? details?.request_id,
      typeof message === 'string' && response.status < 500 ? message : undefined,
      typeof details?.code === 'string' ? details.code : undefined)
  }
  return response.json()
}
