import { useCallback, useEffect, useRef, useState } from 'react'
import { api, ApiError, type Schema } from './api'
import { PatientHistory } from './Analytics'
import {
  announceSuccess, Content, date, Empty, number, Pages, Panel, poll, Problem, time, useResource,
} from './ui'

type Invitation = Schema<'Invitation'>
const queuePageSize = 10
const statuses = {
  pending: 'На проверке',
  queued: 'В очереди отправки',
  approved: 'Утверждено. Канал доставки не настроен',
  accepted: 'Принято провайдером',
  delivered: 'Доставлено',
  failed: 'Ошибка отправки',
  unknown: 'Статус неизвестен',
  stopped: 'Остановлено',
}
const consents = { granted: 'Действует', revoked: 'Отозвано', missing: 'Нет записи' }
const bookings = {
  unknown: 'Сведения о записи неизвестны',
  no_match: 'Подходящей подтверждённой записи нет',
  confirmed_match: 'Есть подходящая подтверждённая запись',
}
const listingLink = (archive: boolean) => archive ? '#overview?invitation_history=1' : '#overview'
const taskLink = (id: string, archive: boolean) => {
  const params = new URLSearchParams({ invitation: id })
  if (archive) params.set('invitation_history', '1')
  return `#overview?${params}`
}

export function InvitationQueue({ archive, selected }: { archive: boolean; selected?: string }) {
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/invitations', 'get', {
    query: { limit: queuePageSize, offset, status: archive ? 'history' : 'active' }, signal,
  }), [archive, offset])
  const queue = useResource(load, poll)
  const total = queue.data?.total
  useEffect(() => {
    if (total !== undefined && offset >= total && offset > 0) {
      setOffset(Math.max(0, Math.ceil(total / queuePageSize) - 1) * queuePageSize)
    }
  }, [total, offset])

  return <Panel title={archive ? 'История приглашений' : 'Приглашения на проверке'}>
    <div className="invitation-toolbar">
      {total !== undefined && <strong aria-live="polite">{archive ? 'Всего задач' : 'Ожидают проверки'} · {number.format(total)}</strong>}
      <a href={listingLink(!archive)}>{archive ? 'К очереди приглашений' : 'История приглашений'}</a>
    </div>
    <Content value={queue}>{data => <>
      {data.items.length
        ? <><div className="queue-labels" aria-hidden="true"><span>Пациент</span><span>Повод</span><span>Приглашение с</span></div>
          <ul className="invitation-list" role="list">{data.items.map(task => <li key={task.id}>
          <div className="queue-patient">
            <a href={taskLink(task.id, archive)} aria-current={selected === task.id ? "true" : undefined}><strong>{task.patient.display_name || 'Карточка пациента'}</strong></a>
            {(archive || !task.can_approve) && <span className="status" data-warning={task.status === 'pending'}>
              {task.status === 'pending' ? 'Нужна ручная проверка' : statuses[task.status]}
            </span>}
          </div>
          <span>{task.reason.label}</span>
          <span><span className="queue-date-prefix">С </span><time dateTime={task.reason.due_date}>{date(task.reason.due_date)}</time></span>
        </li>)}</ul></>
        : <Empty>{archive ? 'Обработанных приглашений пока нет.' : 'Приглашений на проверке пока нет.'}</Empty>}
      <Pages total={data.total} offset={offset} change={setOffset} size={queuePageSize}/>
    </>}</Content>
  </Panel>
}

function pollDelivery(task: Invitation) {
  return task.status === 'queued' || task.status === 'accepted' || task.status === 'unknown'
}

export function InvitationDetail(props: { id: string; archive: boolean; production?: boolean }) {
  const [attempt, setAttempt] = useState(0)
  return <InvitationReview key={attempt} {...props} reload={() => setAttempt(value => value + 1)}/>
}

function InvitationReview({ id, archive, reload, production }: { id: string; archive: boolean; reload: () => void; production?: boolean }) {
  const [failure, setFailure] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const [edit, setEdit] = useState<{ revision: number; text: string }>()
  const [approved, setApproved] = useState<Invitation>()
  const title = useRef<HTMLHeadingElement>(null)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/invitations/{invitation_id}', 'get', {
    params: { invitation_id: id }, signal,
  }), [id])
  const value = useResource(load, pollDelivery)
  const conflict = failure instanceof ApiError && failure.status === 409
  useEffect(() => { title.current?.focus() }, [])

  async function approve(task: Invitation) {
    setBusy(true)
    setFailure(undefined)
    try {
      const result = await api('/api/v1/invitations/{invitation_id}/approve', 'post', {
        params: { invitation_id: id }, body: {
          revision: task.revision,
          ...(edit?.revision === task.revision && edit.text !== task.text ? { text: edit.text } : {}),
        },
      })
      setApproved(result)
      title.current?.focus()
      value.refresh()
      announceSuccess(production ? 'Приглашение утверждено. Канал доставки не настроен.' : 'Приглашение утверждено. Задача поставлена в очередь демо-отправки.')
    } catch (error) {
      setFailure(error)
    } finally {
      setBusy(false)
    }
  }

  return <section className="panel" aria-labelledby="invitation-title">
    <a href={listingLink(archive)}>{archive ? 'К истории приглашений' : 'К очереди приглашений'}</a>
    <h2 ref={title} tabIndex={-1} id="invitation-title">Проверка приглашения</h2>
    <Content value={value}>{data => {
      const task = data.status === 'pending' ? approved ?? data : data
      const draft = edit?.revision === task.revision ? edit.text : task.text
      return <>
        <div className="invitation-toolbar">
          <h3 className="invitation-patient">{task.patient.display_name || 'Карточка пациента'}</h3>
          <span className="status" data-warning={['failed', 'stopped', 'unknown'].includes(task.status)}>{statuses[task.status]}</span>
        </div>
        <div className="invitation-detail">
          <div>
            <h3>Основание</h3>
            <p><strong>{task.reason.label}</strong></p>
            <dl className="facts">
              <div><dt>Дата визита или назначения</dt><dd>{date(task.reason.fact_date)}</dd></div>
              <div><dt>Приглашение с</dt><dd>{date(task.reason.due_date)}</dd></div>
              <div><dt>Источник данных</dt><dd>{task.reason.source}</dd></div>
              <div><dt>{task.status === 'pending' ? 'Согласие на связь' : 'Согласие в черновике'}</dt>
                <dd>{consents[task.consent]}</dd></div>
              <div><dt>Запись пациента</dt><dd>{bookings[task.booking_status]}</dd></div>
            </dl>
            {task.alternatives.length > 0 && <details>
              <summary>Другие поводы · {number.format(task.alternatives.length)}</summary>
              <ul className="workflow">{task.alternatives.map(reason => <li key={`${reason.rule_id}/${reason.fact_date}/${reason.due_date}`}>
                {reason.label} · с {date(reason.due_date)} · {reason.source}
              </li>)}</ul>
            </details>}
            <PatientHistory id={task.patient.id} compact/>
          </div>
          <div>
            <h3>Текст приглашения</h3>
            {task.status === 'pending'
              ? <label className="invitation-editor">Черновик сообщения
                <textarea rows={8} maxLength={2000} value={draft} disabled={busy}
                  onChange={event => setEdit({ revision: task.revision, text: event.target.value })}/>
              </label>
              : <p className="message-text">{task.text}</p>}
            <p className="muted">{production ? 'Канал доставки не настроен' : 'Канал · Демо-провайдер'}</p>
            <details>
              <summary>Версии правила и блоков</summary>
              <p>Правило <span className="identifier">{task.reason.rule_id}</span> · версия {task.reason.rule_version}</p>
              <ul className="workflow">{task.blocks.map(block => <li key={block.id}>
                <span className="identifier">{block.id}</span> · версия {block.version}
              </li>)}</ul>
            </details>
            {task.stop_reason && <p className="notice">{task.stop_reason}</p>}
            {task.status === 'pending' && !task.can_approve && !task.stop_reason && <p className="notice">Нужна ручная проверка. Сверьте согласие на связь и сведения о записи пациента.</p>}
            <Problem error={failure}/>
            {conflict
              ? <button onClick={reload}>Загрузить актуальный черновик</button>
              : task.status === 'pending' && task.can_approve && <button className="primary invitation-approve"
                disabled={busy || value.loading || !!value.error || !draft.trim()} onClick={() => void approve(task)}>
                {busy ? 'Утверждение…' : production ? 'Утвердить' : 'Утвердить и отправить'}
              </button>}
          </div>
        </div>
        <h3>{production ? 'История задачи' : 'История задачи и демо-доставки'}</h3>
        {task.history.length
          ? <ol className="invitation-list" role="list">{task.history.map((event, index) => <li key={`${event.status}/${event.occurred_at}/${index}`}>
            <div><strong>{statuses[event.status]}</strong>{event.reason && <p>{event.reason}</p>}</div>
            <time dateTime={event.occurred_at}>{time(event.occurred_at)}</time>
          </li>)}</ol>
          : <Empty>Событий пока нет.</Empty>}
      </>
    }}</Content>
  </section>
}
