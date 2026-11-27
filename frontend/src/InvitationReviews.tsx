import { useCallback, useRef, useState } from 'react'
import { api, ApiError, type Schema } from './api'
import { Content, date, Empty, number, Pages, Problem, useResource } from './ui'

type InvitationReceipt = Schema<'InvitationQueued'> | Schema<'InvitationApproved'>

const pageSize = 25
const blockMessages = {
  consent_required: 'Зафиксируйте действующее согласие в карточке пациента.',
  draft_missing: 'Сервер пока не подготовил текст приглашения.',
}
const reviewErrors: Record<string, string> = {
  invitation_review_stale: 'Черновик устарел. Обновите очередь и прочитайте новый текст.',
  invitation_consent_required: 'Согласие изменилось. Обновите очередь и проверьте карточку пациента.',
  invitation_draft_missing: 'Черновик больше недоступен. Обновите очередь.',
}
const patientLink = (id: string) => `#patients?patient=${encodeURIComponent(id)}`

export function InvitationReviews({ canEdit, production }: { canEdit: boolean; production?: boolean }) {
  return <section className="review-desk" aria-labelledby="invitation-heading">
    <h2 id="invitation-heading" tabIndex={-1}>Приглашения к проверке</h2>
    {canEdit ? <ReviewQueue production={production}/> : <Empty>Очередь и отправка доступны сотрудникам клиники.</Empty>}
  </section>
}

function ReviewQueue({ production }: { production?: boolean }) {
  const [offset, setOffset] = useState(0)
  const [selection, setSelection] = useState('')
  const [busy, setBusy] = useState(false)
  const [sent, setSent] = useState<InvitationReceipt>()
  const heading = useRef<HTMLHeadingElement>(null)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/invitation-reviews', 'get', {
    query: { limit: pageSize, offset }, signal,
  }), [offset])
  const queue = useResource(load)
  const selected = queue.data?.items.find(item => item.patient_id === selection)
  function open(id: string) {
    setSelection(id)
    requestAnimationFrame(() => heading.current?.focus())
  }
  return <>
    <div className="review-receipt" role="status">
      {sent?.status === 'channel_unconfigured' && <p>Приглашение утверждено. Канал доставки не настроен.</p>}
      {sent?.status === 'queued' && <p>Приглашение передано в демо-очередь. <a href={`#messages?campaign=${encodeURIComponent(sent.campaign_id)}&message=${encodeURIComponent(sent.message_id)}`}>Открыть в журнале</a></p>}
    </div>
    <Content value={queue}>{data => <>
      <div className="review-overview">
        <p className="review-count">Задач в очереди <strong>{number.format(data.total)}</strong></p>
        {data.items.length && !selected ? <button className="primary" type="button" onClick={() => open(data.items[0].patient_id)}>Открыть первую задачу</button> : null}
      </div>
      {data.total === 0 ? <Empty>Сейчас нет приглашений для проверки.</Empty> : <div className="review-workspace" data-selected={Boolean(selected)}>
        <div className="review-list">
          <ul aria-label="Задачи на проверку">{data.items.map(item => <li key={item.patient_id}>
            <button type="button" aria-pressed={item.patient_id === selection} disabled={busy} onClick={() => open(item.patient_id)}>
              <strong>{item.patient_name}</strong>
              <span>{item.blocked_reason === 'consent_required' ? 'Требуется согласие' : item.blocked_reason === 'draft_missing' ? 'Нет черновика' : `Визит ${date(item.last_visit_date)}`}</span>
            </button>
          </li>)}</ul>
          <Pages offset={offset} total={data.total} size={pageSize} disabled={busy} change={next => {
            setSelection('')
            setOffset(next)
          }}/>
        </div>
        {selected && <ReviewDetail key={selected.patient_id} item={selected} heading={heading} production={production}
          canSubmit={!queue.error} busy={busy} setBusy={setBusy} refresh={queue.refresh} back={() => {
            setSelection('')
            document.getElementById('invitation-heading')?.focus()
          }} complete={result => {
            setSent(result)
            setSelection('')
            if (offset > 0 && data.items.length === 1) setOffset(offset - pageSize)
            else queue.refresh()
            requestAnimationFrame(() => document.getElementById('invitation-heading')?.focus())
          }}/>}
      </div>}
    </>}</Content>
  </>
}

function ReviewDetail({ item, heading, canSubmit, busy, setBusy, refresh, back, complete, production }: {
  item: Schema<'InvitationReview'>
  heading: React.Ref<HTMLHeadingElement>
  production?: boolean
  canSubmit: boolean
  busy: boolean
  setBusy: (value: boolean) => void
  refresh: () => void
  back: () => void
  complete: (result: InvitationReceipt) => void
}) {
  const [failure, setFailure] = useState<unknown>()
  const [rejectedToken, setRejectedToken] = useState<string>()
  const token = item.review_token
  const needsReview = Boolean(token && rejectedToken === token)
  const blocked = Boolean(item.blocked_reason)
  async function approve() {
    if (!token || busy || needsReview || blocked || !canSubmit) return
    setBusy(true)
    setFailure(undefined)
    try {
      complete(await api('/api/v1/invitation-reviews/{patient_id}/approve-and-send', 'post', {
        params: { patient_id: item.patient_id }, body: { review_token: token },
      }))
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setRejectedToken(token)
      setFailure(error)
    } finally {
      setBusy(false)
    }
  }
  const failureCopy = failure instanceof ApiError ? reviewErrors[failure.code ?? ''] : undefined
  return <article className="review-detail" aria-labelledby="review-patient-heading" aria-busy={busy}>
    <button type="button" className="link review-back" disabled={busy} onClick={back}>К списку задач</button>
    <header>
      <h3 id="review-patient-heading" ref={heading} tabIndex={-1}>{item.patient_name}</h3>
      <a href={patientLink(item.patient_id)}>Карточка пациента</a>
    </header>
    <p>{item.reason_code === 'LAPSED_AFTER_FIRST_VISIT' && 'С первого и единственного визита прошло не менее 180 дней. Это повод предложить повторный приём.'}</p>
    <dl className="review-facts">
      <div><dt>Последний визит</dt><dd>{date(item.last_visit_date)}</dd></div>
      <div><dt>Приглашение с</dt><dd>{date(item.eligible_on)}</dd></div>
      <div><dt>Согласие на связь</dt><dd>{item.consent_granted ? 'Действует' : 'Требуется'}</dd></div>
    </dl>
    {item.draft && <section className="review-letter" aria-labelledby="review-text-heading">
      <h4 id="review-text-heading">Текст приглашения</h4>
      <p className="message-text">{item.draft.text}</p>
    </section>}
    <details className="review-versions">
      <summary>Версии и дата среза</summary>
      <dl className="facts">
        <div><dt>Срез от</dt><dd>{date(item.as_of_date)}</dd></div>
        <div><dt>Версия среза</dt><dd className="identifier">{item.snapshot_version}</dd></div>
        {item.draft && <div><dt>Версия шаблона</dt><dd>{number.format(item.draft.template_version)}</dd></div>}
      </dl>
      {item.draft && <p>{item.draft.reason}</p>}
      {Boolean(item.draft?.blocks.length) && <p className="muted">Блоки шаблона · {item.draft?.blocks.join(', ')}</p>}
    </details>
    {item.blocked_reason && <p className="notice">{blockMessages[item.blocked_reason]}</p>}
    {failureCopy ? <div className="problem" role="alert">{failureCopy}</div> : <Problem error={failure}/>}
    <div className="review-actions">
      <button type="button" className="primary" disabled={!token || blocked || busy || needsReview || !canSubmit} onClick={() => void approve()}>
        {busy ? (production ? 'Утверждение…' : 'Передаём в очередь…') : production ? 'Утвердить' : 'Утвердить и отправить'}
      </button>
      {needsReview && <button type="button" onClick={() => { setFailure(undefined); refresh() }}>Обновить очередь</button>}
    </div>
  </article>
}
