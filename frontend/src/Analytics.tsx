import { useCallback, useState, type ComponentProps } from 'react'
import { api, type Schema } from './api'
import { Content, date, Empty, money, number, Pages, pageSize, Panel, poll, Problem, label, time, segmentNames, Table, useResource } from './ui'

const loadOverview = (signal: AbortSignal) => api('/api/v1/overview', 'get', { signal })
const loadSegments = (signal: AbortSignal) => api('/api/v1/segments', 'get', { signal, query: { limit: 20 } })

function DashboardTable({ title, headings, rows, numeric }: ComponentProps<typeof Table> & { title: string }) {
  const [size, setSize] = useState(25)
  const [offset, setOffset] = useState(0)
  const start = Math.min(offset, Math.max(0, Math.ceil(rows.length / size) - 1) * size)
  return <details className="panel">
    <summary>{title} · {number.format(rows.length)}</summary>
    {rows.length > 25 && <div className="actions">
      <label>Строк на странице <select value={size} onChange={event => {
        setSize(Number(event.target.value))
        setOffset(0)
      }}><option value={25}>25</option><option value={50}>50</option></select></label>
    </div>}
    <Table headings={headings} numeric={numeric} rows={rows.slice(start, start + size)}/>
    <Pages offset={start} total={rows.length} change={setOffset} size={size}/>
  </details>
}

function Trend({ title, unit, points }: { title: string; unit: string; points: { period: string; day: string; value: number; display: string }[] }) {
  let minimum = 0
  let maximum = 0
  for (const point of points) {
    minimum = Math.min(minimum, point.value)
    maximum = Math.max(maximum, point.value)
  }
  const days = points.map(point => Date.parse(point.day))
  const firstDay = days[0] ?? 0
  const duration = (days.at(-1) ?? firstDay) - firstDay
  const range = maximum - minimum || 1
  const y = (value: number) => 12 + (maximum - value) / range * 136
  const x = (index: number) => duration > 0 ? 12 + (days[index] - firstDay) / duration * 456 : 240
  return <Panel title={title}>
    {points.length ? <>
      <p className="chart-scale">{unit} · {number.format(minimum)}–{number.format(maximum)}</p>
      <svg className="chart" viewBox="0 0 480 160" aria-hidden="true">
        {[12, 46, 80, 114, 148].map(level => <line className="gridline" key={level} x1="12" x2="468" y1={level} y2={level}/>)}
        <line className="baseline" x1="12" x2="468" y1={y(0)} y2={y(0)}/>
        <polyline className="trend" points={points.map((point, index) => `${x(index)},${y(point.value)}`).join(' ')}/>
        {points.length <= 32 && points.map((point, index) => <circle className="dot" key={point.period} cx={x(index)} cy={y(point.value)} r="3"/>)}
      </svg>
      <div className="chart-endpoints">
        <span>{points[0].period} · {points[0].display}</span>
        {points.length > 1 && <span>{points.at(-1)?.period} · {points.at(-1)?.display}</span>}
      </div>
      <DashboardTable title="Значения графика" headings={['Период', 'Значение']} numeric={[1]} rows={points.map(point => ({
        key: point.period, cells: [point.period, point.display],
      }))}/>
    </> : <Empty/>}
  </Panel>
}

const loadRecentImports = (signal: AbortSignal) => api('/api/v1/imports', 'get', { query: { limit: 3 }, signal })
const loadRecentCampaigns = (signal: AbortSignal) => api('/api/v1/campaigns', 'get', { query: { limit: 3 }, signal })

function DeliverySummary({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => api('/api/v1/campaigns/{campaign_id}/results', 'get', {
    params: { campaign_id: id }, signal,
  }), [id])
  const results = useResource(load, poll)
  return <Content value={results}>{data => <div className="notice">
    <strong>Результат недавней рассылки</strong>
    <dl className="facts">
      <div><dt>Принято провайдером</dt><dd>{number.format(data.message_status_counts.accepted ?? 0)}</dd></div>
      <div><dt>Доставлено</dt><dd>{number.format(data.delivered)}</dd></div>
      <div><dt>Ошибка</dt><dd>{number.format(data.message_status_counts.failed ?? 0)}</dd></div>
      <div><dt>Статус неизвестен</dt><dd>{number.format(data.message_status_counts.unknown ?? 0)}</dd></div>
    </dl>
    <a href={`#messages?campaign=${encodeURIComponent(id)}`}>Открыть результаты</a>
  </div>}</Content>
}

function Activity() {
  const imports = useResource(loadRecentImports, poll)
  const campaigns = useResource(loadRecentCampaigns, poll)
  return <div className="columns">
    <Panel title="Служебные события"><Content value={imports}>{data => data.items.length
      ? <Table headings={['Импорт', 'Состояние', 'Аналитика']} rows={data.items.map(item => ({
        key: item.import_id, cells: [time(item.created_at), label(item.status), label(item.analytics_state)],
      }))}/>
      : <Empty>События появятся после загрузки первого XLS.</Empty>}</Content><a href="#imports">Все импорты →</a></Panel>
    <Panel title="Последние рассылки"><Content value={campaigns}>{data => {
      const latest = data.find(item => item.started_at)
      return data.length ? <>
        <Table headings={['Создана', 'Состояние']} rows={data.map(item => ({
        key: item.id, cells: [<a href={`#${item.started_at ? 'messages' : 'campaigns'}?campaign=${item.id}`}>{time(item.created_at)}</a>,
          item.status === 'completed' ? 'Обработка завершена' : label(item.status)],
        }))}/>
        {latest && <DeliverySummary id={latest.id}/>}
      </> : <Empty>Подготовьте первую рассылку после проверки аудитории.</Empty>
    }}</Content><a href="#campaigns">Все рассылки →</a></Panel>
  </div>
}

export function Overview({ employeeId, canEdit }: { employeeId?: string | null; canEdit: boolean }) {
  const overview = useResource(loadOverview, poll)
  const segments = useResource(loadSegments, poll)
  const preferenceKey = employeeId ? `ilfa.chart-period.${employeeId}` : undefined
  const [monthly, setMonthly] = useState(() => {
    try { return !preferenceKey || localStorage.getItem(preferenceKey) !== 'daily' } catch { return true }
  })
  return <>
    <Content value={overview}>{data => {
      if (!data.snapshot) return <section className="panel hero" id="clinic-analytics" tabIndex={-1}><h2>Загрузите данные для первого среза</h2>
        <p>После обработки XLS здесь появятся визиты, пациенты и выручка. Следите за публикацией среза в истории импортов.</p>
        <a className="button primary" href="#imports">{canEdit ? 'Перейти к импорту' : 'Открыть историю импортов'}</a></section>
      const series = monthly
        ? data.visits_monthly.map(item => ({ ...item, day: item.month, period: item.month.slice(0, 7) }))
        : data.visits_daily.map(item => ({ ...item, day: item.visit_date, period: date(item.visit_date) }))
      return <>
        <section className="clinic-summary" id="clinic-analytics" tabIndex={-1} aria-labelledby="clinic-metrics">
          <div className="section-heading"><div>
            <h2 id="clinic-metrics">Показатели клиники</h2>
            <p className="muted">Данные на {date(data.snapshot.as_of_date)}</p>
          </div><div className="actions">{canEdit && <a href="#patients">Пациенты и сегменты</a>}<a href="#imports">История импортов</a></div></div>
          <dl className="metrics">{[
            ['Визиты', number.format(data.visit_count)], ['Известные начисления', money(data.revenue)], ['Уникальные пациенты', number.format(data.patient_count)],
          ].map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
        </section>
        <div className="actions"><label>Группировка графиков <select value={monthly ? 'monthly' : 'daily'} onChange={event => {
          const period = event.target.value
          setMonthly(period === 'monthly')
          try { if (preferenceKey) localStorage.setItem(preferenceKey, period) } catch { /* Browser preference is optional. */ }
        }}>
          <option value="monthly">По месяцам</option><option value="daily">По дням</option>
        </select></label></div>
        <div className="columns">
          <Trend title="Визиты по времени" unit="Визиты" points={series.map(item => ({ period: item.period, day: item.day, value: item.visit_count, display: number.format(item.visit_count) }))}/>
          <Trend title="Известные начисления по времени" unit="Рубли" points={series.map(item => ({ period: item.period, day: item.day, value: Number(item.revenue), display: money(item.revenue) }))}/>
        </div>
        <DashboardTable title="Выручка по услугам" headings={['Услуга', 'Количество', 'Выручка']} numeric={[1, 2]} rows={data.service_revenue.map(item => ({
          key: item.service_name, cells: [item.service_name, item.quantity, money(item.revenue)],
        }))}/>
        <DashboardTable title="Когорты LTV" headings={['Когорта', 'Горизонт, дней', 'Пациенты', 'Выручка на пациента']} numeric={[1, 2, 3]} rows={data.ltv_cohorts.map(item => ({
          key: `${item.cohort_month}-${item.horizon_days}`,
          cells: [item.cohort_month.slice(0, 7), item.horizon_days, item.cohort_size, money(item.revenue_per_patient)],
        }))}/>
      </>
    }}</Content>
    <Panel title="Размеры сегментов"><Content value={segments}>{data => <>
      {data.snapshot && <p>Срез сегментов от {date(data.snapshot.as_of_date)}</p>}
      <p className="muted">Один пациент может входить в несколько групп. Сумма по группам может превышать число уникальных пациентов.</p>
      <Table headings={['Сегмент', 'Условия', 'Пациенты']} numeric={[2]} rows={data.items.map(item => ({
        key: item.segment_id, cells: [segmentNames[item.segment_id], segmentConditions[item.segment_id], number.format(item.patient_count)],
      }))}/>
    </>}</Content></Panel>
    <Activity/>
  </>
}

export function ClinicalTools({ id, showDraft = true }: { id: string; showDraft?: boolean }) {
  const [result, setResult] = useState<Schema<'PatientTools'>>()
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)

  return <section>
    {showDraft && <h3>Прогноз и черновик приглашения</h3>}
    <button disabled={busy} onClick={async () => {
      setBusy(true)
      setResult(undefined)
      setError(undefined)
      try {
        setResult(await api('/api/v1/patients/{patient_id}/clinical-tools', 'get', {
          params: { patient_id: id },
        }))
      } catch (failure) { setError(failure) } finally { setBusy(false) }
    }}>{busy ? 'Расчёт…' : 'Рассчитать по данным пациента'}</button>
    <Problem error={error}/>
    {result && <div aria-live="polite">
      {result.prediction ? <>
        <p>Вероятность возврата за 90 дней · {number.format(result.prediction.probability * 100)}%</p>
        <p className="muted">Срез от {date(result.prediction.as_of_date)} · Модель {result.prediction.algorithm} · {result.prediction.version} · Обучена {time(result.prediction.trained_at)}</p>
      </> : <p>Модель прогноза пока недоступна.</p>}
      {showDraft && (result.draft ? <div className="message-preview">
        <strong>Черновик приглашения</strong>
        <p className="message-text">{result.draft.text}</p>
        <p>{result.draft.reason}</p>
        <small className="muted">{result.draft.blocks.join(" · ")}</small>
      </div> : <p>{result.draft_reason}</p>)}
    </div>}
  </section>
}

export function PatientHistory({ id, canEdit, compact = false }: { id: string; canEdit: boolean; compact?: boolean }) {
  const [failure, setFailure] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/patients/{patient_id}', 'get', {
    params: { patient_id: id }, query: { limit: pageSize, offset }, signal,
  }), [id, offset])
  const value = useResource(load, poll)
  const card = <Content value={value}>{data => {
    const visits = data.visits.items ?? []
    const firstVisit = date(data.first_visit_date)
    const lastVisit = date(data.last_visit_date)
    const next = data.contacts?.find(contact => contact.status === 'В очереди на проверку')
      ?? data.contacts?.find(contact => contact.due_date >= (data.snapshot?.as_of_date ?? ''))
      ?? data.contacts?.[0]
    const chronology = (entries: typeof visits) => entries.length ? <ol className="visit-timeline">
      {entries.map(visit => {
        const services = visit.services ?? []
        const overview = <>
          <time dateTime={visit.visit_date}>{date(visit.visit_date)}</time>
          <span>{services[0]?.name ?? 'Услуги не указаны'}
            {services.length > 1 && <small>Ещё услуг: {services.length - 1}</small>}</span>
          <span className="visit-amount">{visit.revenue == null ? 'Начисления неизвестны' : money(visit.revenue)}</span>
        </>
        return <li key={visit.id}>{services.length ? <details>
          <summary className="visit-summary">{overview}</summary>
          <ul className="visit-services">{services.map((service, index) =>
            <li key={index}>{service.name}{service.doctor && <small>{service.doctor}</small>}</li>
          )}</ul>
        </details> : <div className="visit-summary">{overview}</div>}</li>
      })}
    </ol> : <Empty>Визиты в этом срезе отсутствуют.</Empty>
    const fullCard = <div className={compact ? 'patient-card patient-card-compact' : 'patient-card'}>
      <header className="patient-profile">
        {compact
          ? <h3 className="patient-name">{data.surname} {data.given_name}</h3>
          : <h2 className="patient-name">{data.surname} {data.given_name}</h2>}
        {data.snapshot && <p className="muted">Данные на {date(data.snapshot.as_of_date)}</p>}
        <dl className="patient-stats">
          <div><dt>Визитов в срезе</dt><dd>{number.format(data.frequency)}</dd><dd className="muted">Первый визит {firstVisit}</dd></div>
          <div><dt>Последний визит</dt><dd>{lastVisit}</dd></div>
          <div><dt>Типичный интервал</dt><dd>{data.typical_interval_days == null
            ? 'Недостаточно данных для оценки регулярности' : `${number.format(data.typical_interval_days)} дн.`}</dd>
            {data.typical_interval_days != null && <dd className="muted">Медиана по {number.format(data.interval_visit_days)} датам визитов</dd>}</div>
        </dl>
      </header>
      <section className="panel patient-visits">
        <h3>История визитов</h3>
        {chronology(visits)}
        <Pages offset={offset} total={data.visits.total} change={setOffset}/>
      </section>
      <div className="patient-side">
        <section className="panel patient-contact">
          <h3>Связь с пациентом</h3>
          <p className="patient-consent"><span>Согласие на связь</span><strong>{data.messaging_consent == null
            ? 'Нет записи' : data.messaging_consent ? 'Действует' : 'Отозвано'}</strong></p>
          {canEdit && <button disabled={busy} onClick={async () => {
            const granted = !data.messaging_consent
            if (!window.confirm(granted ? 'Зафиксировать полученное согласие на связь?' : 'Зафиксировать отзыв согласия на связь?')) return
            setBusy(true)
            setFailure(undefined)
            try {
              await api('/api/v1/patients/{patient_id}/messaging-consent', 'put', { params: { patient_id: id }, body: { granted, expected_updated_at: data.consent_updated_at ?? null } })
              value.refresh()
            } catch (error) { setFailure(error); value.refresh() } finally { setBusy(false) }
          }}>{data.messaging_consent ? 'Зафиксировать отзыв согласия' : 'Зафиксировать согласие'}</button>}
          <Problem error={failure}/>
          <ClinicalTools key={`${id}/${data.consent_updated_at ?? ''}/${data.snapshot?.version ?? ''}`} id={id} showDraft={!compact}/>
          {next && <div className="patient-next">
            <h4>Плановый контакт</h4>
            <strong>{next.label}</strong>
            <p>{date(next.due_date)} <span className="muted">{next.status}</span></p>
          </div>}
          <details className="patient-reasons">
            <summary>Все поводы для контакта</summary>
            <ul className="patient-context">
              {data.contacts?.map(contact => <li key={contact.rule_id}>
                <strong>{contact.label}</strong>
                <div>{date(contact.due_date)} · {contact.status}</div>
                <div className="muted">{contact.source} · {date(contact.fact_date)}</div>
                {contact.rule_id === 'last-visit' && <p>Дата по правилу клиники. Проверьте визиты после даты среза.</p>}
              </li>)}
              <li><strong>Контроль после имплантации</strong>
                <p>Вручную сверьте этап имплантации, назначенный срок и состоявшийся контроль. В XLS указаны услуги.</p></li>
              <li><strong>Обсуждение комплексного лечения</strong>
                <p>{data.possible_unfinished_stage ? 'По справочнику услуг есть возможный незавершённый этап. Сверьте его с планом лечения.' : 'Подтверждённый план комплексного лечения в XLS отсутствует.'}</p></li>
            </ul>
          </details>
        </section>
        <section className="panel">
          <h3>Сегменты</h3>
          {data.memberships.length ? <ul className="patient-context">
            {data.memberships.map(item => <li key={item.segment_id}>
              <strong>{segmentNames[item.segment_id]}</strong>
              <p className="muted">{reasons[item.reason_code] ?? item.reason_code}</p>
            </li>)}
          </ul> : <Empty>Пациент не входит в сегменты среза.</Empty>}
        </section>
      </div>
    </div>
    return compact ? <>
      {offset === 0 && <><h3>Последние визиты</h3>{chronology(visits.slice(0, 3))}</>}
      <details className="invitation-prediction"><summary>Карточка пациента</summary>{fullCard}</details>
    </> : fullCard
  }}</Content>
  return card
}
const reasons: Record<string, string> = {
  FIRST_VISIT_WITHIN_30_DAYS: 'Первый визит за последние 30 дней',
  REPEAT_AND_REVENUE_AT_LEAST_20000: 'Два визита или больше и выручка от 20 000 ₽',
  EXACTLY_ONE_VISIT: 'В срезе учтён ровно один визит',
  NO_VISIT_FOR_180_DAYS: 'С последнего визита прошло не менее 180 дней',
}

const segmentConditions: Record<Schema<'SegmentId'>, string> = {
  new: reasons.FIRST_VISIT_WITHIN_30_DAYS,
  repeat_high_revenue: reasons.REPEAT_AND_REVENUE_AT_LEAST_20000,
  one_time: reasons.EXACTLY_ONE_VISIT,
  long_absent: reasons.NO_VISIT_FOR_180_DAYS,
}

export const patientLink = (id: string) => `#patients?patient=${encodeURIComponent(id)}`

export function Patients({ canEdit, patient }: { canEdit: boolean; patient: string }) {
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState('')
  const [segment, setSegment] = useState<Schema<'SegmentId'> | ''>('')
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/patients', 'get', {
    query: { segment_id: segment || undefined, offset, limit: pageSize, search: search || undefined }, signal,
  }), [segment, offset, search])
  const value = useResource(load, poll)
  if (patient) return <>
    <a className="patient-back" href="#patients">К списку пациентов</a>
    <PatientHistory key={patient} id={patient} canEdit={canEdit}/>
  </>
  return <Panel title="Список пациентов">
    <form className="actions filterbar patient-filters" onSubmit={event => {
      event.preventDefault()
      setSearch(query.trim())
      setOffset(0)
    }}>
      <label>Имя или фамилия <input type="search" name="patient" autoComplete="off" maxLength={120} value={query} onChange={event => setQuery(event.target.value)}/></label>
      <label>Сегмент <select value={segment} onChange={event => {
        setSegment(event.target.value as typeof segment)
        setOffset(0)
      }}><option value="">Все пациенты</option>{Object.entries(segmentNames).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>
      <button className="primary">Найти</button>
      {(search || segment) && <button type="button" onClick={() => {
        setQuery(''); setSearch(''); setSegment(''); setOffset(0)
      }}>Сбросить фильтры</button>}
    </form>
    <Content value={value}>{data => <>
      {data.snapshot
        ? <p>Найдено {number.format(data.total)} · Срез от {date(data.snapshot.as_of_date)}</p>
        : <p>Дождитесь публикации среза после <a href="#imports">импорта</a>.</p>}
      {segment && <p className="notice">{segmentNames[segment]} · {segmentConditions[segment]}</p>}
      <Table headings={['Пациент', 'Первый визит', 'Последний визит', 'Визиты', 'Сегменты']} numeric={[3]} rows={data.items.map(item => ({
        key: item.patient_id,
        cells: [<a className="patient-link" href={patientLink(item.patient_id)}>
          {[item.surname, item.given_name].filter(Boolean).join(' ') || 'Карточка пациента'}
        </a>, date(item.first_visit_date), date(item.last_visit_date), item.frequency, item.memberships.map(entry => segmentNames[entry.segment_id]).join(', ') || '—'],
      }))}/>
      <Pages offset={offset} total={data.total} change={setOffset}/>
    </>}</Content>
  </Panel>
}
