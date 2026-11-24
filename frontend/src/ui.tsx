import { useEffect, useState, type ReactNode } from 'react'
import { ApiError } from './api'

type Resource<T> = { data?: T; error?: unknown; loading: boolean }

export function useResource<T>(
  load: (signal: AbortSignal) => Promise<T>,
  shouldPoll?: (data: T) => boolean,
) {
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<Resource<T> & { load?: typeof load; attempt?: number }>({ loading: true })
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let remaining = 30
    async function refresh() {
      try {
        const data = await load(controller.signal)
        if (controller.signal.aborted) return
        setState({ data, loading: false, load, attempt })
        if (shouldPoll?.(data) && remaining-- > 0) timer = setTimeout(refresh, 2000)
      } catch (error) {
        if (!controller.signal.aborted) {
          setState(previous => ({
            data: previous.load === load && previous.attempt === attempt && !(error instanceof ApiError && [401, 403].includes(error.status))
              ? previous.data : undefined,
            error, loading: false, load, attempt,
          }))
        }
      }
    }
    void refresh()
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [load, shouldPoll, attempt])
  return {
    ...(state.load === load && state.attempt === attempt ? state : { loading: true } as Resource<T>),
    refresh: () => setAttempt(value => value + 1),
  }
}

export function Problem({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null
  return <div className="problem" role="alert">{error instanceof ApiError
    ? <>{error.status === 403 && '403 · '}{error.message}{error.requestId && <small> Запрос {error.requestId}</small>}</>
    : 'Связь с API прервалась.'} {retry && <button onClick={retry}>Обновить</button>}</div>
}

export function Content<T>({ value, children }: {
  value: Resource<T> & { refresh: () => void }
  children: (data: T) => ReactNode
}) {
  return <>{value.loading && <p role="status">Загрузка…</p>}
    <Problem error={value.error} retry={value.refresh}/>
    {value.data !== undefined && children(value.data)}</>
}

export function Panel({ title, children }: { title: string; children: ReactNode }) {
  return <section className="panel"><h2>{title}</h2>{children}</section>
}

export function Empty({ children = 'Данных пока нет.' }: { children?: ReactNode }) {
  return <p className="empty">{children}</p>
}

export function Table({ headings, rows }: { headings: string[]; rows: { key: string; cells: ReactNode[] }[] }) {
  if (!rows.length) return <Empty/>
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={headings.join(', ')}>
    <table><thead><tr>{headings.map(heading => <th key={heading} scope="col">{heading}</th>)}</tr></thead>
      <tbody>{rows.map(row => <tr key={row.key}>{row.cells.map((cell, index) => <td key={headings[index]}>{cell ?? '—'}</td>)}</tr>)}</tbody>
    </table></div>
}

export const pageSize = 20
export function Pages({ offset, total, change }: { offset: number; total: number; change: (offset: number) => void }) {
  if (total <= pageSize && !offset) return null
  return <div className="actions">
    <button disabled={!offset} onClick={() => change(Math.max(0, offset - pageSize))}>Назад</button>
    <span aria-live="polite">{total ? Math.min(offset + 1, total) : 0}–{Math.min(offset + pageSize, total)} из {total}</span>
    <button disabled={offset + pageSize >= total} onClick={() => change(offset + pageSize)}>Далее</button>
  </div>
}

export const number = new Intl.NumberFormat('ru-RU')
const rubles = new Intl.NumberFormat('ru-RU', { style: 'currency', currency: 'RUB' })
export const money = (value: string) => rubles.format(value as never)
const calendar = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeZone: 'Europe/Moscow' })
const timestamp = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Moscow' })
export const date = (value?: string | null) => value ? calendar.format(new Date(value)) : '—'
export const time = (value?: string | null) => value ? timestamp.format(new Date(value)) : '—'
export const segmentNames = { new: 'Новые', repeat_high_revenue: 'Повторные с высокой выручкой', one_time: 'Разовые', long_absent: 'Давно без визитов' }
const labels: Record<string, string> = {
  uploading: 'Загрузка файлов', queued: 'В очереди', processing: 'Обработка', data_saved: 'Данные сохранены',
  completed: 'Завершено', completed_with_errors: 'Завершено с ошибками', failed: 'Ошибка',
  pending: 'Ожидает обработки', refreshing: 'Обновляется', ready: 'Готово', imported: 'Импортирован',
  duplicate: 'Дубликат', rejected: 'Отклонён', needs_review: 'Нужна проверка', draft: 'Черновик',
  approved: 'Подтверждена', running: 'Выполняется', cancelled: 'Отменена', accepted: 'Принято',
  delivered: 'Доставлено', unknown: 'Неизвестно', skipped: 'Пропущено', treatment: 'Получатели',
  control: 'Контроль', excluded: 'Исключён', CONSENT_REVOKED: 'Согласие отозвано',
  CAMPAIGN_INACTIVE: 'Кампания остановлена', OCCASION_OUTDATED: 'Повод больше не актуален',
  NO_CONSENT: 'Согласие отсутствует',
}
export const label = (value: string) => labels[value] ?? value

export function Counts({ values }: { values: Record<string, number> }) {
  return <Table headings={['Категория', 'Количество']} rows={Object.entries(values).map(([key, value]) => ({
    key, cells: [label(key), number.format(value)],
  }))}/>
}
