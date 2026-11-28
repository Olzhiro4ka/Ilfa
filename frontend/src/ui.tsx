import { useEffect, useState, type ReactNode, type Ref } from 'react'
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
    async function refresh() {
      try {
        const data = await load(controller.signal)
        if (controller.signal.aborted) return
        setState({ data, loading: false, load, attempt })
        if (shouldPoll?.(data)) timer = setTimeout(refresh, shouldPoll === poll ? 4000 : 2000)
      } catch (error) {
        if (!controller.signal.aborted) {
          setState(previous => ({
            data: previous.load === load && !(error instanceof ApiError && [401, 403].includes(error.status))
              ? previous.data : undefined,
            error, loading: false, load, attempt,
          }))
          if (shouldPoll && !(error instanceof ApiError && [401, 403, 404].includes(error.status))) {
            timer = setTimeout(refresh, 6000)
          }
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
    ...(state.load === load && (state.data !== undefined || state.attempt === attempt) ? state : { loading: true } as Resource<T>),
    refresh: () => setAttempt(value => value + 1),
  }
}

export const poll = () => true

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
    {!!value.error && value.data !== undefined && <p className="notice">Показаны последние полученные данные.</p>}
    {value.data !== undefined && children(value.data)}</>
}

export function announceSuccess(message: string) {
  window.dispatchEvent(new CustomEvent('ilfa-success', { detail: message }))
}

export function Toast() {
  const [message, setMessage] = useState('')
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>
    function show(event: Event) {
      clearTimeout(timer)
      setMessage((event as CustomEvent<string>).detail)
      timer = setTimeout(() => setMessage(''), 5000)
    }
    window.addEventListener('ilfa-success', show)
    return () => {
      clearTimeout(timer)
      window.removeEventListener('ilfa-success', show)
    }
  }, [])
  return <div className="toast-region" role="status">{message && <p>{message}</p>}</div>
}

export function Panel({ title, children, headingRef }: { title: string; children: ReactNode; headingRef?: Ref<HTMLHeadingElement> }) {
  return <section className="panel"><h2 ref={headingRef} tabIndex={headingRef ? -1 : undefined}>{title}</h2>{children}</section>
}

export function Empty({ children = 'Данных пока нет.' }: { children?: ReactNode }) {
  return <p className="empty">{children}</p>
}

export function Table({ headings, rows, numeric = [] }: { headings: string[]; numeric?: number[]; rows: { key: string; cells: ReactNode[] }[] }) {
  if (!rows.length) return <Empty/>
  return <div className="table-scroll" tabIndex={0} role="region" aria-label={headings.join(', ')}>
    <table><thead><tr>{headings.map((heading, index) => <th key={heading} scope="col" className={numeric.includes(index) ? 'numeric' : undefined}>{heading}</th>)}</tr></thead>
      <tbody>{rows.map(row => <tr key={row.key}>{row.cells.map((cell, index) => <td key={headings[index]} className={numeric.includes(index) ? 'numeric' : undefined}>{cell ?? '—'}</td>)}</tr>)}</tbody>
    </table></div>
}

export const pageSize = 20
export function Pages({ offset, total, change, size = pageSize, disabled = false }: { offset: number; total: number; change: (offset: number) => void; size?: number; disabled?: boolean }) {
  if (total <= size && !offset) return null
  return <div className="actions">
    <button disabled={disabled || !offset} onClick={() => change(Math.max(0, offset - size))}>Назад</button>
    <span aria-live="polite">{total ? Math.min(offset + 1, total) : 0}–{Math.min(offset + size, total)} из {total}</span>
    <button disabled={disabled || offset + size >= total} onClick={() => change(offset + size)}>Далее</button>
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
  approved: 'Подтверждена', running: 'Выполняется', cancelled: 'Отменена', accepted: 'Принято провайдером',
  delivered: 'Доставлено', unknown: 'Статус неизвестен', skipped: 'Пропущено', treatment: 'Получатели',
  control: 'Контроль', excluded: 'Исключён', CONSENT_REVOKED: 'Согласие отозвано',
  CAMPAIGN_INACTIVE: 'Кампания остановлена', OCCASION_OUTDATED: 'Повод больше не актуален',
  NO_CONSENT: 'Согласие отсутствует',
  NOT_EXACTLY_ONE_VISIT: 'Количество визитов отличается от одного',
  FIRST_VISIT_TOO_RECENT: 'После первого визита ещё не прошло 180 дней',
  LAPSED_AFTER_FIRST_VISIT: 'Единственный визит был не менее 180 дней назад',
  XLS_CORRUPT: 'Не удалось прочитать XLS', XLS_UNSUPPORTED_FORMAT: 'Неподдерживаемый формат',
  XLS_FILE_TOO_LARGE: 'Файл больше допустимого размера', XLS_INVALID_DATE: 'Дата визита не распознана',
  XLS_INVALID_NUMBER: 'Число или сумма не распознаны', XLS_INVALID_SERVICE_ROW: 'Строка услуги заполнена некорректно',
  XLS_AMBIGUOUS_LAYOUT: 'Несколько подходящих вариантов структуры', XLS_LAYOUT_MISMATCH: 'Структура листа отличается от ожидаемой',
  XLS_REQUIRED_FIELD_MISSING: 'Обязательное поле не заполнено', XLS_MISSING_DOCTOR: 'Отсутствует имя врача',
  XLS_PATIENT_KEY_CONFLICT: 'Данные пациента требуют сверки', XLS_UNCONFIRMED_VISIT_KEY: 'Ключ визита требует сверки',
  XLS_VISIT_NUMBER_MISMATCH: 'Номер визита отличается', XLS_OBJECT_INTEGRITY: 'Проверка целостности файла не пройдена',
  XLS_READ_FAILED: 'Хранилище не вернуло файл',

}
export const label = (value: string) => labels[value] ?? value

export function Status({ value }: { value: string }) {
  return <span className="status" data-warning={['failed', 'rejected', 'unknown', 'completed_with_errors', 'needs_review'].includes(value)}>{label(value)}</span>
}

export function Counts({ values }: { values: Record<string, number> }) {
  return <Table headings={['Категория', 'Количество']} numeric={[1]} rows={Object.entries(values).map(([key, value]) => ({
    key, cells: [label(key), number.format(value)],
  }))}/>
}
