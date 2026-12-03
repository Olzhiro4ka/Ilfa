import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError, type Schema } from './api'
import { employeeName } from './staff'
import { announceSuccess, Content, Counts, date, Empty, label, money, number, Panel, poll, Problem, Status as StatusBadge, Table, time, useResource } from './ui'

const scenarioName = 'Пригласить на повторный визит'
const audienceRule = 'Один визит в загруженной истории, прошло не менее 180 дней.'

const loadCampaigns = (signal: AbortSignal) => api('/api/v1/campaigns', 'get', { signal })

export function Campaigns({ canEdit, production, showMessages }: { canEdit: boolean; production?: boolean; showMessages: (id: string) => void }) {
  const campaigns = useResource(loadCampaigns, poll)
  const [id, setId] = useState(() => new URLSearchParams(location.hash.split('?')[1]).get('campaign') ?? '')
  const creationKey = useRef('')
  const campaignTrigger = useRef<HTMLButtonElement>(null)
  const listHeading = useRef<HTMLHeadingElement>(null)
  const [creating, setCreating] = useState(false)
  function select(id: string, trigger?: HTMLButtonElement) {
    if (!window.dispatchEvent(new Event('ilfa-signout', { cancelable: true }))) return
    setCreating(false)
    setId(id)
    history.replaceState(null, '', id ? `#campaigns?campaign=${encodeURIComponent(id)}` : '#campaigns')
    if (!id) {
      const source = trigger ?? campaignTrigger.current
      const target = source?.isConnected ? source : listHeading.current
      target?.focus()
    }
    campaignTrigger.current = id ? trigger ?? null : null
  }
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)

  return <>
    <div className="campaign-toolbar">
      <p className="muted">{production ? 'Канал доставки не настроен' : 'Деморежим · Пациенты не получат сообщения'}</p>
      {canEdit && <button className={id || creating ? undefined : 'primary'} type="button" disabled={busy} aria-expanded={creating} onClick={() => {
        if (busy) return
        if (!creating && !window.dispatchEvent(new Event('ilfa-signout', { cancelable: true }))) return
        if (!creating) {
          setId('')
          campaignTrigger.current = null
          history.replaceState(null, '', '#campaigns')
        }
        setCreating(!creating)
      }}>{creating ? 'Закрыть форму' : 'Новая рассылка'}</button>}
    </div>
    {creating && canEdit && <Panel title="Новая рассылка">
      <form onSubmit={async event => {
        event.preventDefault()
        if (busy) return
        setBusy(true)
        setError(undefined)
        creationKey.current ||= crypto.randomUUID()
        try {
          const campaign = await api('/api/v1/campaigns', 'post', { body: {
            window_days: 30, control_percent: 0, creation_key: creationKey.current,
          } })
          creationKey.current = ''
          select(campaign.id)
          announceSuccess('Черновик создан.')
          campaigns.refresh()
        } catch (failure) { setError(failure) } finally { setBusy(false) }
      }}>
        <div className="scenario-card"><strong>{scenarioName}</strong><p>{audienceRule}</p></div>
        <Problem error={error}/>
        <button className="primary" disabled={busy}>{busy ? 'Создание…' : 'Создать черновик'}</button>
      </form>
    </Panel>}
    {id && <Campaign key={id} id={id} canEdit={canEdit} changed={campaigns.refresh} showMessages={showMessages} close={() => select('')}/>}
    <Panel title="Список кампаний" headingRef={listHeading}><Content value={campaigns}>{data => data.length ?
      <Table headings={['Сценарий', 'Создана', 'Статус']} rows={data.map(item => ({
        key: item.id, cells: [<button className="link" aria-expanded={id === item.id} onClick={event => select(id === item.id ? '' : item.id, event.currentTarget)}>
          {scenarioName}
        </button>, time(item.created_at), <StatusBadge value={item.status}/>],
      }))}/> : <p className="empty">Рассылок пока нет.</p>}</Content></Panel>
  </>
}

type DraftFields = { window_days: number; control_percent: number; expected_revision: number }

function DraftEditor({ data, busy, setBusy, canSave, saved, refresh }: {
  data: Schema<'CampaignView'>; busy: boolean; setBusy: (value: boolean) => void
  canSave: () => boolean; saved: () => void; refresh: () => void
}) {
  const [draft, setDraft] = useState<DraftFields>()
  const [error, setError] = useState<unknown>()
  const revision = data.revision ?? 1
  const fields = draft ?? { window_days: data.window_days ?? 30, control_percent: data.control_percent ?? 0,
    expected_revision: revision }
  const conflict = !!draft && (revision !== draft.expected_revision || data.status !== 'draft')
  useEffect(() => {
    if (!draft) return
    function leave(event: BeforeUnloadEvent) { event.preventDefault() }
    function confirmLeave(event: Event) {
      if (!window.confirm('Настройки черновика ещё не сохранены. Уйти со страницы?')) event.preventDefault()
    }
    window.addEventListener('beforeunload', leave)
    window.addEventListener('ilfa-signout', confirmLeave)
    return () => {
      window.removeEventListener('beforeunload', leave)
      window.removeEventListener('ilfa-signout', confirmLeave)
    }
  }, [draft])

  if (data.status !== 'draft' && !draft) return <details>
    <summary>Настройки оценки</summary>
    <dl className="facts">
      <div><dt>Окно повторных визитов</dt><dd>{data.window_days == null ? '—' : `${data.window_days} дней`}</dd></div>
      <div><dt>Контрольная группа</dt><dd>{data.control_percent == null ? '—' : `${data.control_percent}%`}</dd></div>
    </dl>
  </details>
  return <details>
    <summary>Настройки оценки</summary>
    <form onSubmit={async event => {
      event.preventDefault()
      if (!draft || conflict || busy || !canSave()) return
      setBusy(true)
      setError(undefined)
      try {
        await api('/api/v1/campaigns/{campaign_id}', 'patch', { params: { campaign_id: data.id }, body: draft })
        setDraft(undefined)
        announceSuccess('Черновик сохранён.')
        saved()
      } catch (error) { setError(error); refresh() } finally { setBusy(false) }
    }}>
      {conflict && <p className="problem" role="alert">Кампания изменилась. Текущая версия {revision},
        окно {data.window_days} дней, контроль {data.control_percent}%. Ваши значения сохранены в форме.</p>}
      <div className="actions">
        <label>Сколько дней после запуска считать повторные визиты <input type="number" min="1" max="365" required disabled={busy} value={fields.window_days || ''}
          onChange={event => setDraft({ ...fields, window_days: Number(event.target.value) })}/></label>
        <label>Контрольная группа, % <input type="number" min="0" max="99" required disabled={busy} value={fields.control_percent}
          onChange={event => setDraft({ ...fields, control_percent: Number(event.target.value) })}/></label>
        <button disabled={!draft || busy || conflict}>Сохранить черновик</button>
        {draft && <button type="button" disabled={busy} onClick={() => { setDraft(undefined); setError(undefined) }}>Принять актуальную версию</button>}
        {conflict && data.status === 'draft' && <button type="button" disabled={busy} onClick={() => {
          setDraft({ ...fields, expected_revision: revision }); setError(undefined)
        }}>Применить мои значения к новой версии</button>}
      </div>
      <p className="muted">Контрольная группа нужна для сравнения. Эти пациенты не получат сообщение.</p>
      <Problem error={error}/>
    </form>
  </details>
}

function Campaign({ id, canEdit, changed, showMessages, close }: {
  id: string; canEdit: boolean; changed: () => void; showMessages: (id: string) => void; close: () => void
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  const load = useCallback((signal: AbortSignal) => api('/api/v1/campaigns/{campaign_id}', 'get', {
    params: { campaign_id: id }, signal,
  }), [id])
  const campaign = useResource(load, poll)
  const [loadedPreview, setPreview] = useState<Schema<'Preview'>>()
  const [edits, setEdits] = useState<Record<string, string>>({})
  const hasEdits = Object.keys(edits).length > 0
  useEffect(() => {
    if (!hasEdits) return
    function leave(event: BeforeUnloadEvent) { event.preventDefault() }
    function confirmLeave(event: Event) {
      if (!window.confirm('Правки сообщений ещё не утверждены. Уйти со страницы?')) event.preventDefault()
    }
    window.addEventListener('beforeunload', leave)
    window.addEventListener('ilfa-signout', confirmLeave)
    return () => {
      window.removeEventListener('beforeunload', leave)
      window.removeEventListener('ilfa-signout', confirmLeave)
    }
  }, [hasEdits])
  const [confirmed, setConfirmed] = useState(false)
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)

  const [test, setTest] = useState<Schema<'DemoTest'>>()

  function discardEdits() {
    return !hasEdits || window.confirm('После пересчёта правки сообщений будут сброшены. Продолжить?')
  }

  async function action(next: 'preview' | 'approve' | 'start' | 'demo-test' | 'cancel') {
    if (next === 'preview' && !discardEdits()) return
    setBusy(true)
    setError(undefined)
    try {
      const options = { params: { campaign_id: id } }
      if (next === 'preview') {
        const result = await api('/api/v1/campaigns/{campaign_id}/preview', 'post', options)
        setPreview(result)
        setEdits({})
        setTest(undefined)
        setConfirmed(false)
      } else if (next === 'demo-test') {
        setTest(await api('/api/v1/campaigns/{campaign_id}/demo-test', 'post', options))
      } else {
        if (next === 'approve' && loadedPreview?.review_token) {
          await api('/api/v1/campaigns/{campaign_id}/approve', 'post', {
            ...options, body: { review_token: loadedPreview.review_token, recipient_edits: edits },
          })
        } else if (next === 'approve') return
        else if (next === 'cancel') await api('/api/v1/campaigns/{campaign_id}/cancel', 'post', options)
        else await api('/api/v1/campaigns/{campaign_id}/start', 'post', options)
        setPreview(undefined)
        setEdits({})
        setConfirmed(false)
        campaign.refresh()
        changed()
        if (next === 'start') showMessages(id)
        announceSuccess(next === 'approve' ? 'Аудитория и шаблон утверждены.'
          : next === 'cancel' ? 'Кампания остановлена.' : 'Кампания передана на обработку.')
      }
    } catch (failure) {
      if (next === 'approve') setConfirmed(false)
      if (failure instanceof ApiError && failure.status === 409) campaign.refresh()
      setError(failure)
    } finally { setBusy(false) }
  }

  return <>
    <section className="panel" aria-labelledby="campaign-detail">
      <button className="link" onClick={close}>К списку кампаний</button>
      <h2 id="campaign-detail" ref={heading} tabIndex={-1}>{scenarioName}</h2>
      <Content value={campaign}>{data => {
        const preview = data.status === 'draft' || !loadedPreview?.review_token ? loadedPreview : undefined
        const template = preview?.template ?? data.template
        return <>
          <div className="campaign-meta">
            <span className="status">{data.status === 'completed' ? 'Обработка завершена' : label(data.status)}</span>
            {data.updated_by && <span className="muted">Последняя правка · {employeeName(data.updated_by)} · {time(data.updated_at)}</span>}
          </div>
          <Problem error={error}/>
          {busy && <p role="status">Выполняется запрос…</p>}
          <div className="campaign-review">
            <section>
              <h3>Кому отправим</h3>
              <p>{audienceRule}</p>
              {(preview || data.as_of_date) && <p className="muted">Аудитория по данным на {date(preview?.as_of_date ?? data.as_of_date)}</p>}
              {preview && <>
                <dl className="audience-counts">
                  <div><dt>Получат сообщение</dt><dd>{number.format(preview.assignments.treatment ?? 0)}</dd></div>
                  <div><dt>Не получат</dt><dd>{number.format((preview.assignments.excluded ?? 0) + (preview.assignments.control ?? 0))}</dd></div>
                </dl>
                <details><summary>Почему часть пациентов не получит сообщение</summary>
                  {!!preview.assignments.control && <p>В контрольной группе · {number.format(preview.assignments.control)}</p>}
                  <Counts values={Object.fromEntries(Object.entries(preview.reason_counts).filter(([reason]) => reason !== 'LAPSED_AFTER_FIRST_VISIT'))}/>
                  {!preview.assignments.excluded && !preview.assignments.control && <p>Все подходящие пациенты включены.</p>}
                </details>
              </>}
              {canEdit && ['draft', 'approved'].includes(data.status) && <button onClick={() => void action('preview')} disabled={busy}>
                {data.status === 'draft' ? 'Рассчитать аудиторию и показать текст' : 'Посмотреть утверждённый состав'}
              </button>}
            </section>
            <section>
              <h3>Что получит пациент</h3>
              {template ? <div className="message-preview">
                <strong>Стоматология «Ильфа»</strong>
                <p className="message-text">{template.rendered_text}</p>
                {template.reason && <p>{template.reason}</p>}
                {template.blocks && <small className="muted">{template.blocks.join(' · ')}</small>}
                <small className="muted">{template.blocks ? 'Общий вариант' : `Шаблон v${template.version}`}</small>
              </div> : <p className="muted">После расчёта здесь появится текст сообщения.</p>}
              {preview && <RecipientMessages key={preview.review_token ?? 'approved'}
                examples={preview.examples} edits={edits} editable={canEdit && data.status === 'draft'}
                busy={busy} onEdit={(patientId, value, original) => {
                  setEdits(current => {
                    const next = { ...current }
                    if (value === original) delete next[patientId]
                    else next[patientId] = value
                    return next
                  })
                  setConfirmed(false)
                }}/>}
              {canEdit && data.status === 'draft' && preview && <>
                {data.is_demo && <button disabled={busy} onClick={() => void action('demo-test')}>Проверить на тестовом получателе</button>}
                {test && <p className="notice" role="status">Тестовый результат · {label(test.status)} · шаблон v{test.template.version}. Получатель синтетический.</p>}
              </>}
            </section>
          </div>
          {(canEdit || data.status !== 'draft') && <DraftEditor data={data} refresh={campaign.refresh}
            busy={busy} setBusy={setBusy} canSave={discardEdits}
            saved={() => { setPreview(undefined); setEdits({}); setTest(undefined); setConfirmed(false); campaign.refresh(); changed() }}/>}
          {canEdit && ['draft', 'approved', 'running'].includes(data.status) && <section className="campaign-launch">
            <h3>Проверка и запуск</h3>
            {data.status === 'draft' && (preview ? <>
              <p>Утверждение зафиксирует {number.format(preview.assignments.treatment ?? 0)} получателей по срезу от {date(preview.as_of_date)} и версию шаблона {preview.template.version}.</p>
              <label className="check"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/> Состав аудитории и текст проверены</label>
              <button className="primary" disabled={busy || !confirmed || !preview.review_token || Object.values(edits).some(text => !text.trim())} onClick={() => void action('approve')}>Подтвердить аудиторию и текст</button>
            </> : <p>Рассчитайте аудиторию и проверьте сообщение перед подтверждением.</p>)}
            {data.status === 'approved' && <>
              <p>Аудитория и текст подтверждены.{preview && <> В списке на отправку · {number.format(preview.assignments.treatment ?? 0)}.</>} Пациенты не получат сообщения.</p>
              {data.is_demo ? <button className="primary" disabled={busy} onClick={() => void action('start')}>Запустить деморассылку</button> : <p>Канал доставки не настроен.</p>}
            </>}
            {['approved', 'running'].includes(data.status) && <button disabled={busy}
              onClick={() => {
                if (window.confirm('Остановить обработку? Сообщения, которые провайдер уже принял, останутся в истории.')) void action('cancel')
              }}>Остановить рассылку</button>}
          </section>}
          {data.started_at && <section className="campaign-launch">
            <h3>История отправок кампании</h3>
            <p className="muted">Кампания запущена {time(data.started_at)}</p>
            <button className="primary" onClick={() => showMessages(id)}>Открыть историю отправок</button>
          </section>}
        </>
      }}</Content>
    </section>
    {campaign.data?.started_at && <Results id={id}/>}
  </>
}

function RecipientMessages({ examples, edits, editable, busy, onEdit }: {
  examples: Schema<'AudienceExample'>[]; edits: Record<string, string>; editable: boolean; busy: boolean
  onEdit: (patientId: string, value: string, original: string) => void
}) {
  const [search, setSearch] = useState('')
  const [index, setIndex] = useState(0)
  const recipients = useMemo(() => examples.filter(example => example.assignment === 'treatment' && example.text), [examples])
  const query = search.trim().toLocaleLowerCase('ru')
  const matches = useMemo(() => recipients.filter(example => example.text?.toLocaleLowerCase('ru').includes(query)), [recipients, query])
  const selected = matches[index]
  const original = selected?.text ?? ''
  const value = selected ? edits[selected.patient_id] ?? original : ''

  if (!recipients.length) return null
  return <details className="recipient-messages">
    <summary>Тексты для получателей</summary>
    <label>Поиск по имени или исходному тексту
      <input type="search" value={search} onChange={event => { setSearch(event.target.value); setIndex(0) }}/>
    </label>
    {selected ? <>
      <div className="actions">
        <button disabled={index === 0} onClick={() => setIndex(index - 1)}>Назад</button>
        <span role="status">{index + 1} из {matches.length}</span>
        <button disabled={index + 1 === matches.length} onClick={() => setIndex(index + 1)}>Далее</button>
      </div>
      {editable ? <div className="message-preview">
        <label>Текст сообщения
          <textarea rows={9} maxLength={2000} value={value} disabled={busy} aria-invalid={!value.trim()}
            onChange={event => onEdit(selected.patient_id, event.target.value, original)}/>
        </label>
        {!value.trim() && <p className="problem" role="alert">Введите текст сообщения.</p>}
        {value !== original && <button disabled={busy} onClick={() => onEdit(selected.patient_id, original, original)}>
          Вернуть исходный текст
        </button>}
      </div> : <div className="message-preview"><p className="message-text">{value}</p></div>}
    </> : <p role="status">Получатели не найдены.</p>}
    {editable && <p className="muted">Правки сохранятся при подтверждении аудитории и текста.</p>}
  </details>
}

const statuses = ['all', 'queued', 'accepted', 'delivered', 'failed', 'unknown', 'skipped'] as const
type Status = typeof statuses[number]
function Events({ id, close }: { id: string; close: () => void }) {
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/messages/{message_id}/events', 'get', {
    params: { message_id: id }, query: { limit: 50, offset }, signal,
  }), [id, offset])
  const events = useResource(load, poll)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  return <Panel title="История событий" headingRef={heading}>
    <p className="muted">Сообщение <span className="identifier">{id.slice(0, 8)}</span> из выбранной кампании</p>
    <div className="actions"><button onClick={events.refresh}>Обновить события</button>
      <button className="link" onClick={close}>К сообщениям кампании</button></div>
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
  const results = useResource(load, poll)
  return <Panel title="Результаты кампании"><button onClick={results.refresh}>Обновить результаты</button>
    <Content value={results}>{data => <>
      <p>{data.metric_label}</p>
      <dl className="audience-counts results-summary">
        <div><dt>Доставлено</dt><dd>{number.format(data.delivered)}</dd></div>
        <div><dt>Вернулись на приём</dt><dd>{number.format(data.treatment.returned_patients)}</dd></div>
      </dl>
      <p>Считаем повторные визиты с {date(data.window_start)} до {date(data.window_end_exclusive)}. Последняя дата в подсчёт не входит.</p>
      <p className="muted">Принято провайдером · {number.format(data.accepted)}</p>
      <Table headings={['Группа', 'Назначено', 'Вернулись', 'Визиты', 'Доля возврата, %']} numeric={[1, 2, 3, 4]} rows={[
        { name: 'Получатели', group: data.treatment }, { name: 'Контроль', group: data.control },
      ].filter(item => item.name !== 'Контроль' || data.control_enabled).map(({ name, group }) => ({
        key: name, cells: [name, group.assigned, group.returned_patients, group.visits, group.return_rate_pct],
      }))}/>
      {data.difference_pp != null && <p>Разница долей возврата · {data.difference_pp} п. п.</p>}
      <p>Завершение кампании означает обработку заданий. Поздние события провайдера могут изменить счётчики.</p>
      <h3>Воронка по текущим статусам</h3><Counts values={data.message_status_counts}/>
      <div className="columns">
        <div><h3>Исключены из аудитории</h3><Counts values={data.excluded_by_reason}/></div>
        <div><h3>Пропущены при отправке</h3><Counts values={data.skipped_by_reason}/></div>
      </div>
      <p>Сценарный результат · {money(data.economics.scenario_net)}</p>
    </>}</Content>
  </Panel>
}

function MessageList({ id, initialMessage }: { id: string; initialMessage: string }) {
  const [status, setStatus] = useState<Status>('all')
  const [offset, setOffset] = useState(0)
  const [message, setMessage] = useState(initialMessage)
  const messageTrigger = useRef<HTMLButtonElement>(null)
  const listHeading = useRef<HTMLHeadingElement>(null)
  function closeMessage() {
    setMessage('')
    const target = messageTrigger.current?.isConnected ? messageTrigger.current : listHeading.current
    target?.focus()
  }
  const load = useCallback((signal: AbortSignal) => api('/api/v1/campaigns/{campaign_id}/messages', 'get', {
    params: { campaign_id: id }, query: { limit: 50, offset, status: status === 'all' ? undefined : status }, signal,
  }), [id, offset, status])
  const messages = useResource(load, poll)
  return <>
    <Panel title="Статусы сообщений" headingRef={listHeading}>
      <div className="actions filterbar">
        <label>Статус доставки <select value={status} onChange={event => {
          setStatus(event.target.value as Status)
          setOffset(0)
          setMessage('')
        }}>
          {statuses.map(key => <option key={key} value={key}>{key === 'all' ? 'Все статусы' : label(key)}</option>)}
        </select></label>
        <button onClick={messages.refresh}>Обновить сообщения</button>
      </div>
      <p className="muted">В очереди — ожидает обработки. Пропущено — отправка исключена при проверке.
        Неизвестный результат сначала сверяют с провайдером.</p>
      <Content value={messages}>{data => <>
        <Table headings={['Сообщение', 'Статус', 'Причина пропуска']} rows={data.items.map(item => ({ key: item.id, cells: [
            <button className="link" aria-expanded={message === item.id} onClick={event => {
              messageTrigger.current = event.currentTarget
              setMessage(message === item.id ? '' : item.id)
            }}>
              События <span className="identifier">{item.id.slice(0, 8)}</span>
            </button>, <StatusBadge value={item.status}/>, item.skip_reason && label(item.skip_reason),
          ] }))}/>
        <div className="actions"><span>Страница {number.format(offset / 50 + 1)}</span>
          <button disabled={!offset} onClick={() => { setOffset(offset - 50); setMessage('') }}>Назад</button>
          <button disabled={data.total == null ? data.items.length < 50 : offset + 50 >= data.total} onClick={() => { setOffset(offset + 50); setMessage('') }}>Далее</button>
        </div>
      </>}</Content>
    </Panel>
    {message && <Events key={message} id={message} close={closeMessage}/>}
    <Results id={id}/>
  </>
}

export function Messages({ id, messageId, select, canEdit }: { id: string; messageId: string; select: (id: string) => void; canEdit: boolean }) {
  const campaigns = useResource(loadCampaigns, poll)
  return <>
    <Panel title="Выбор кампании"><Content value={campaigns}>{data => data.length ? <label>Кампания <select value={id} onChange={event => select(event.target.value)}>
      <option value="">Выберите кампанию</option>
      {data.map(campaign => <option key={campaign.id} value={campaign.id}>{time(campaign.created_at)} · {label(campaign.status)} · {campaign.id.slice(0, 8)}</option>)}
    </select></label> : <Empty>Создайте кампанию, чтобы просмотреть сообщения и результаты.</Empty>}</Content></Panel>
    {id && <p><a href={`#campaigns?campaign=${encodeURIComponent(id)}`}>К настройкам кампании</a></p>}
    {id && (canEdit ? <MessageList key={`${id}/${messageId}`} id={id} initialMessage={messageId}/> : <>
      <p className="notice">Доступны сводные результаты. Для просмотра отдельных сообщений нужна роль сотрудника.</p>
      <Results key={id} id={id}/>
    </>)}
  </>
}
