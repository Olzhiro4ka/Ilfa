import { useCallback, useState } from 'react'
import { api, type Schema } from './api'
import { Content, Counts, date, Empty, label, money, number, Panel, Problem, Table, time, useResource } from './ui'

const loadCampaigns = (signal: AbortSignal) => api('/api/v1/campaigns', 'get', { signal })

export function Campaigns({ showMessages }: { showMessages: (id: string) => void }) {
  const campaigns = useResource(loadCampaigns)
  const [id, setId] = useState('')
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)

  return <>
    <Panel title="Новая кампания">
      <form onSubmit={async event => {
        event.preventDefault()
        const fields = new FormData(event.currentTarget)
        setBusy(true)
        setError(undefined)
        try {
          const campaign = await api('/api/v1/campaigns', 'post', { body: {
            window_days: Number(fields.get('days')), control_percent: Number(fields.get('control')),
          } })
          setId(campaign.id)
          campaigns.refresh()
        } catch (failure) { setError(failure) } finally { setBusy(false) }
      }}>
        <p>Сценарий «Возврат после первого визита»</p>
        <div className="actions">
          <label>Окно, дней <input type="number" name="days" min="1" max="365" defaultValue="30" required/></label>
          <label>Контрольная группа, % <input type="number" name="control" min="0" max="99" defaultValue="0" required/></label>
        </div>
        <Problem error={error}/>
        <button className="primary" disabled={busy}>{busy ? 'Создание…' : 'Создать черновик'}</button>
      </form>
    </Panel>
    {id && <Campaign key={id} id={id} changed={campaigns.refresh} showMessages={showMessages}/>}
    <Panel title="Список кампаний"><Content value={campaigns}>{data => <Table headings={['Создана', 'Статус', 'Окно, дней']} rows={data.map(item => ({
      key: item.id, cells: [<button className="link" aria-expanded={id === item.id} onClick={() => setId(id === item.id ? '' : item.id)}>
        {time(item.created_at)}
      </button>, label(item.status), item.window_days],
    }))}/>}</Content></Panel>
  </>
}

function Campaign({ id, changed, showMessages }: { id: string; changed: () => void; showMessages: (id: string) => void }) {
  const load = useCallback((signal: AbortSignal) => api('/api/v1/campaigns/{campaign_id}', 'get', {
    params: { campaign_id: id }, signal,
  }), [id])
  const campaign = useResource(load)
  const [preview, setPreview] = useState<Schema<'Preview'>>()
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)

  async function action(next: 'preview' | 'approve' | 'start') {
    setBusy(true)
    setError(undefined)
    try {
      const options = { params: { campaign_id: id } }
      if (next === 'preview') {
        setPreview(undefined)
        setConfirmed(false)
        setPreview(await api('/api/v1/campaigns/{campaign_id}/preview', 'post', options))
      } else {
        if (next === 'approve') await api('/api/v1/campaigns/{campaign_id}/approve', 'post', options)
        else await api('/api/v1/campaigns/{campaign_id}/start', 'post', options)
        setPreview(undefined)
        setConfirmed(false)
        campaign.refresh()
        changed()
        if (next === 'start') showMessages(id)
      }
    } catch (failure) {
      if (next === 'approve') { setPreview(undefined); setConfirmed(false) }
      setError(failure)
    } finally { setBusy(false) }
  }

  return <Panel title="Подготовка кампании"><Content value={campaign}>{data => <>
    <div className="actions"><span className="demo">Демо</span><strong>{label(data.status)}</strong>
      {data.as_of_date && <span>Срез от {date(data.as_of_date)}</span>}</div>
    {data.template && <p className="message-text">{data.template.rendered_text}</p>}
    <Problem error={error}/>
    {busy && <p role="status">Выполняется запрос…</p>}
    {['draft', 'approved'].includes(data.status) && <>
      <button onClick={() => void action('preview')} disabled={busy}>{data.status === 'draft' ? 'Предпросмотр и состав' : 'Посмотреть утверждённый состав'}</button>
      {preview && <div className="preview">
        <h3>Состав аудитории</h3>
        <p>Срез от {date(preview.as_of_date)} · Шаблон v{preview.template.version}</p>
        <p className="message-text">{preview.template.rendered_text}</p>
        <Counts values={preview.assignments}/>
        <h3>Причины исключения</h3><Counts values={preview.reason_counts}/>
        <h3>Примеры из аудитории</h3>
        <Table headings={['Пациент', 'Назначение', 'Причина', 'Сообщение']} rows={preview.examples.map(example => ({
          key: example.patient_id, cells: [example.patient_id, label(example.assignment), example.reason_code && label(example.reason_code), example.text],
        }))}/>
        {data.status === 'draft' && <><label className="check"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/> Состав аудитории и шаблон проверены</label>
        <button className="primary" disabled={busy || !confirmed} onClick={() => void action('approve')}>Подтвердить кампанию</button></>}
      </div>}
    </>}
    {data.status === 'approved' && <button className="primary" disabled={busy} onClick={() => void action('start')}>Запустить кампанию</button>}
    {data.started_at && <button onClick={() => showMessages(id)}>Открыть сообщения</button>}
  </>}</Content></Panel>
}

const statuses = ['all', 'queued', 'accepted', 'delivered', 'failed', 'unknown', 'skipped'] as const
type Status = typeof statuses[number]
const pollResults = (result: Schema<'CampaignResults'>) => ['running', 'completed'].includes(result.status)
const pollMessages = (messages: Schema<'MessageHistory'>) => messages.items.length === 0 ||
  messages.items.some(message => ['queued', 'accepted', 'unknown'].includes(message.status))

function Events({ id }: { id: string }) {
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/messages/{message_id}/events', 'get', {
    params: { message_id: id }, query: { limit: 50, offset }, signal,
  }), [id, offset])
  const events = useResource(load)
  return <Panel title="История событий"><button onClick={events.refresh}>Обновить события</button>
    <Content value={events}>{data => <>
      <Table headings={['Событие', 'Время события', 'Получено сервером']} rows={data.items.map(item => ({
        key: item.provider_event_id, cells: [label(item.status), time(item.occurred_at), time(item.received_at)],
      }))}/>
      <div className="actions">
        {offset > 0 && <button onClick={() => setOffset(offset - 50)}>Ранее</button>}
        {data.items.length === 50 && <button onClick={() => setOffset(offset + 50)}>Далее</button>}
      </div>
    </>}</Content>
  </Panel>
}

function Results({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => api('/api/v1/campaigns/{campaign_id}/results', 'get', {
    params: { campaign_id: id }, signal,
  }), [id])
  const results = useResource(load, pollResults)
  return <Panel title="Результаты кампании"><button onClick={results.refresh}>Обновить результаты</button>
    <Content value={results}>{data => <>
      <p>{data.metric_label}</p>
      <dl className="facts">
        <div><dt>Начало окна</dt><dd>{date(data.window_start)}</dd></div>
        <div><dt>Конец окна (исключая)</dt><dd>{date(data.window_end_exclusive)}</dd></div>
        <div><dt>Принято провайдером</dt><dd>{data.accepted}</dd></div>
        <div><dt>Доставлено</dt><dd>{data.delivered}</dd></div>
      </dl>
      <Table headings={['Группа', 'Назначено', 'Вернулись', 'Визиты', 'Доля возврата, %']} rows={[
        { name: 'Получатели', group: data.treatment }, { name: 'Контроль', group: data.control },
      ].filter(item => item.name !== 'Контроль' || data.control_enabled).map(({ name, group }) => ({
        key: name, cells: [name, group.assigned, group.returned_patients, group.visits, group.return_rate_pct],
      }))}/>
      {data.difference_pp != null && <p>Разница долей возврата · {data.difference_pp} п. п.</p>}
      <h3>Воронка по текущим статусам</h3><Counts values={data.message_status_counts}/>
      <div className="columns">
        <div><h3>Исключены из аудитории</h3><Counts values={data.excluded_by_reason}/></div>
        <div><h3>Пропущены при отправке</h3><Counts values={data.skipped_by_reason}/></div>
      </div>
      <p>Сценарный результат · {money(data.economics.scenario_net)}</p>
    </>}</Content>
  </Panel>
}

function MessageList({ id }: { id: string }) {
  const [status, setStatus] = useState<Status>('all')
  const [offset, setOffset] = useState(0)
  const [message, setMessage] = useState('')
  const load = useCallback((signal: AbortSignal) => api('/api/v1/campaigns/{campaign_id}/messages', 'get', {
    params: { campaign_id: id }, query: { limit: 50, offset }, signal,
  }), [id, offset])
  const messages = useResource(load, pollMessages)
  return <>
    <Panel title="Статусы сообщений">
      <button onClick={messages.refresh}>Обновить сообщения</button>
      <div className="tabs" role="group" aria-label="Фильтр сообщений по статусу">{statuses.map(key => <button key={key}
        aria-pressed={status === key} onClick={() => { setStatus(key); setMessage('') }}>{key === 'all' ? 'Все' : label(key)}</button>)}</div>
      <p className="muted">Фильтр действует на текущей странице списка.</p>
      <Content value={messages}>{data => <>
        <Table headings={['Сообщение', 'Статус', 'Причина пропуска']} rows={data.items.filter(item => status === 'all' || item.status === status)
          .map(item => ({ key: item.id, cells: [
            <button className="link" aria-expanded={message === item.id} onClick={() => setMessage(message === item.id ? '' : item.id)}>
              События <span className="identifier">{item.id.slice(0, 8)}</span>
            </button>, label(item.status), item.skip_reason && label(item.skip_reason),
          ] }))}/>
        <div className="actions"><span>Страница {number.format(offset / 50 + 1)}</span>
          <button disabled={!offset} onClick={() => { setOffset(offset - 50); setMessage('') }}>Назад</button>
          <button disabled={data.items.length < 50} onClick={() => { setOffset(offset + 50); setMessage('') }}>Далее</button>
        </div>
      </>}</Content>
    </Panel>
    {message && <Events key={message} id={message}/>}
    <Results id={id}/>
  </>
}

export function Messages({ id, select }: { id: string; select: (id: string) => void }) {
  const campaigns = useResource(loadCampaigns)
  return <>
    <div className="actions"><span className="demo">Демо</span><span>Отправка через демо-провайдера</span></div>
    <Panel title="Выбор кампании"><Content value={campaigns}>{data => data.length ? <label>Кампания <select value={id} onChange={event => select(event.target.value)}>
      <option value="">Выберите кампанию</option>
      {data.map(campaign => <option key={campaign.id} value={campaign.id}>{time(campaign.created_at)} · {label(campaign.status)} · {campaign.id.slice(0, 8)}</option>)}
    </select></label> : <Empty>Создайте кампанию, чтобы просмотреть сообщения и результаты.</Empty>}</Content></Panel>
    {id && <MessageList key={id} id={id}/>}
  </>
}
