import { useCallback, useState } from 'react'
import { api, type Schema } from './api'
import { Content, date, Empty, money, number, Pages, pageSize, Panel, segmentNames, Table, useResource } from './ui'

const loadOverview = (signal: AbortSignal) => api('/api/v1/overview', 'get', { signal })
const loadSegments = (signal: AbortSignal) => api('/api/v1/segments', 'get', { signal, query: { limit: 20 } })

function Trend({ title, points }: { title: string; points: { period: string; day: string; value: number; display: string }[] }) {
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
      <svg className="chart" viewBox="0 0 480 160" aria-hidden="true">
        {[12, 46, 80, 114, 148].map(level => <line className="gridline" key={level} x1="12" x2="468" y1={level} y2={level}/>)}
        <line className="baseline" x1="12" x2="468" y1={y(0)} y2={y(0)}/>
        <polyline className="trend" points={points.map((point, index) => `${x(index)},${y(point.value)}`).join(' ')}/>
        {points.length <= 32 && points.map((point, index) => <circle className="dot" key={point.period} cx={x(index)} cy={y(point.value)} r="3"/>)}
      </svg>
      <div className="chart-endpoints"><span>{points[0].period} · {points[0].display}</span><span>{points.at(-1)?.period} · {points.at(-1)?.display}</span></div>
      <details><summary>Значения графика</summary><Table headings={['Период', 'Значение']} rows={points.map(point => ({
        key: point.period, cells: [point.period, point.display],
      }))}/></details>
    </> : <Empty/>}
  </Panel>
}

export function Overview() {
  const overview = useResource(loadOverview)
  const segments = useResource(loadSegments)
  const [monthly, setMonthly] = useState(true)
  return <>
    <Content value={overview}>{data => {
      if (!data.snapshot) return <Panel title="Срез аналитики"><Empty>Срез появится после обработки первого импорта.</Empty></Panel>
      const series = monthly
        ? data.visits_monthly.map(item => ({ ...item, day: item.month, period: item.month.slice(0, 7) }))
        : data.visits_daily.map(item => ({ ...item, day: item.visit_date, period: date(item.visit_date) }))
      return <>
        <p className="snapshot">Дата среза <strong>{date(data.snapshot.as_of_date)}</strong></p>
        <div className="metrics">{[
          ['Визиты', number.format(data.visit_count)], ['Выручка', money(data.revenue)], ['Пациенты', number.format(data.patient_count)],
        ].map(([name, value]) => <div key={name}><span>{name}</span><strong>{value}</strong></div>)}</div>
        <div className="actions"><label>Период графиков <select value={monthly ? 'monthly' : 'daily'} onChange={event => setMonthly(event.target.value === 'monthly')}>
          <option value="monthly">По месяцам</option><option value="daily">По дням</option>
        </select></label></div>
        <div className="columns">
          <Trend title="Визиты по времени" points={series.map(item => ({ period: item.period, day: item.day, value: item.visit_count, display: number.format(item.visit_count) }))}/>
          <Trend title="Выручка по времени" points={series.map(item => ({ period: item.period, day: item.day, value: Number(item.revenue), display: money(item.revenue) }))}/>
        </div>
        <Panel title="Выручка по услугам"><Table headings={['Услуга', 'Количество', 'Выручка']} rows={data.service_revenue.map(item => ({
          key: item.service_name, cells: [item.service_name, item.quantity, money(item.revenue)],
        }))}/></Panel>
        <Panel title="Когорты LTV"><Table headings={['Когорта', 'Горизонт, дней', 'Пациенты', 'Выручка на пациента']} rows={data.ltv_cohorts.map(item => ({
          key: `${item.cohort_month}-${item.horizon_days}`,
          cells: [item.cohort_month.slice(0, 7), item.horizon_days, item.cohort_size, money(item.revenue_per_patient)],
        }))}/></Panel>
      </>
    }}</Content>
    <Panel title="Размеры сегментов"><Content value={segments}>{data => <>
      {data.snapshot && <p>Срез сегментов от {date(data.snapshot.as_of_date)}</p>}
      <Table headings={['Сегмент', 'Пациенты']} rows={data.items.map(item => ({
        key: item.segment_id, cells: [segmentNames[item.segment_id], number.format(item.patient_count)],
      }))}/>
    </>}</Content></Panel>
  </>
}

function PatientHistory({ id }: { id: string }) {
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/patients/{patient_id}', 'get', {
    params: { patient_id: id }, query: { limit: pageSize, offset }, signal,
  }), [id, offset])
  const value = useResource(load)
  return <Panel title="Карточка пациента"><Content value={value}>{data => <>
    <p>{data.surname} {data.given_name} · Срез от {date(data.snapshot?.as_of_date)}</p>
    <h3>Причины попадания в сегменты</h3>
    <Table headings={['Сегмент', 'Причина']} rows={data.memberships.map(item => ({
      key: item.segment_id, cells: [segmentNames[item.segment_id], reasons[item.reason_code] ?? item.reason_code],
    }))}/>
    <h3>История визитов</h3>
    <Table headings={['Дата визита', 'Выручка']} rows={data.visits.items.map(item => ({
      key: item.id, cells: [date(item.visit_date), money(item.revenue)],
    }))}/>
    <Pages offset={offset} total={data.visits.total} change={setOffset}/>
  </>}</Content></Panel>
}
const reasons: Record<string, string> = {
  FIRST_VISIT_WITHIN_30_DAYS: 'Первый визит недавно',
  REPEAT_AND_REVENUE_AT_LEAST_20000: 'Повторные визиты и высокая выручка',
  EXACTLY_ONE_VISIT: 'Зарегистрирован один визит',
  NO_VISIT_FOR_180_DAYS: 'С последнего визита прошло много времени',
}

export function Patients() {
  const [segment, setSegment] = useState<Schema<'SegmentId'> | ''>('')
  const [offset, setOffset] = useState(0)
  const [patient, setPatient] = useState('')
  const load = useCallback((signal: AbortSignal) => api('/api/v1/patients', 'get', {
    query: { segment_id: segment || undefined, offset, limit: pageSize }, signal,
  }), [segment, offset])
  const value = useResource(load)
  return <>
    <Panel title="Список пациентов">
      <label>Сегмент <select value={segment} onChange={event => {
        setSegment(event.target.value as typeof segment)
        setOffset(0)
        setPatient('')
      }}><option value="">Все пациенты</option>{Object.entries(segmentNames).map(([key, text]) => <option key={key} value={key}>{text}</option>)}</select></label>
      <Content value={value}>{data => <>
        {data.snapshot && <p>Срез от {date(data.snapshot.as_of_date)}</p>}
        <Table headings={['Пациент', 'Последний визит', 'Визиты', 'Сегменты']} rows={data.items.map(item => ({
          key: item.patient_id,
          cells: [<button className="link" aria-expanded={patient === item.patient_id} onClick={() => setPatient(patient === item.patient_id ? '' : item.patient_id)}>
            {[item.surname, item.given_name].filter(Boolean).join(' ') || 'Карточка пациента'}
          </button>, date(item.last_visit_date), item.frequency, item.memberships.map(entry => segmentNames[entry.segment_id]).join(', ') || '—'],
        }))}/>
        <Pages offset={offset} total={data.total} change={next => { setOffset(next); setPatient('') }}/>
      </>}</Content>
    </Panel>
    {patient && <PatientHistory key={patient} id={patient}/>}
  </>
}
