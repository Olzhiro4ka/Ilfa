import { useCallback, useState, type FormEvent } from 'react'
import { api, type Schema } from './api'
import { Content, Panel, Problem, useResource } from './ui'

const roles = { admin: 'Администратор', operator: 'Оператор', viewer: 'Наблюдатель' } as const
const loadStaff = (signal: AbortSignal) => api('/api/v1/staff', 'get', { signal })
const timestamp = new Intl.DateTimeFormat('ru-RU', {
  timeZone: 'Europe/Moscow', dateStyle: 'short', timeStyle: 'medium',
})
const actions: Record<string, string> = {
  'staff.login': 'Вход', 'staff.bootstrap': 'Создание первого администратора',
  'staff.password': 'Смена пароля', 'staff.create': 'Создание аккаунта',
  'staff.update': 'Изменение доступа', 'staff.reset-password': 'Сброс пароля',
  'staff.revoke-sessions': 'Отзыв сессий', 'staff.recover': 'Восстановление доступа',
  'campaign.create': 'Создание кампании', 'campaign.approve': 'Утверждение кампании',
  'campaign.update': 'Изменение кампании', 'campaign.cancel': 'Отмена кампании',
  'campaign.start': 'Запуск кампании', 'consent.grant': 'Фиксация согласия',
  'consent.revoke': 'Отзыв согласия', 'invitation.approve': 'Утверждение приглашения',
  'invitation.create': 'Создание приглашения',
  'import.create': 'Создание пачки', 'import.finalize': 'Загрузка пачки',
  'analytics.enqueue': 'Запрос пересчёта', 'analytics.complete': 'Итог пересчёта',
  'analytics.publish': 'Публикация среза',
  'import.complete': 'Обработка пачки', 'model.activate': 'Активация модели',
  'model.rollback': 'Откат модели',
}

export function StaffLogin({ changed }: { changed: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    setBusy(true)
    setError(undefined)
    try {
      await api('/api/v1/session/login', 'post', {
        body: { login: String(data.get('login')), password: String(data.get('password')) },
      })
      changed()
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }
  return <form onSubmit={submit}>
    <label>Логин <input name="login" autoComplete="username" required maxLength={64}/></label>
    <label>Пароль <input name="password" type="password" autoComplete="current-password" required maxLength={256}/></label>
    <Problem error={error}/>
    <button className="primary" disabled={busy}>Войти</button>
  </form>
}

export function PasswordForm({ changed, temporary }: { changed: () => void; temporary?: boolean }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    if (data.get('password') !== data.get('confirm')) {
      setError(new Error('Повтор пароля не совпадает.'))
      return
    }
    setBusy(true)
    setError(undefined)
    try {
      await api('/api/v1/session/password', 'post', {
        body: { current_password: String(data.get('current')), password: String(data.get('password')) },
      })
      changed()
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }
  return <form onSubmit={submit}>
    <label>{temporary ? 'Временный пароль' : 'Текущий пароль'} <input name="current" type="password" autoComplete="current-password" required/></label>
    <label>Новый пароль <input name="password" type="password" autoComplete="new-password" required minLength={12} maxLength={256}/></label>
    <label>Повторите новый пароль <input name="confirm" type="password" autoComplete="new-password" required/></label>
    <Problem error={error}/>
    <button className="primary" disabled={busy}>Сохранить пароль и войти заново</button>
  </form>
}

export function StaffAdmin() {
  const staff = useResource(loadStaff)
  const [password, setPassword] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  async function run(operation: () => Promise<{ temporary_password?: string | null } | void>) {
    setBusy(true)
    setError(undefined)
    setPassword(undefined)
    try {
      const result = await operation()
      setPassword(result?.temporary_password ?? undefined)
      staff.refresh()
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }
  function update(employee: Schema<'Employee'>, role = employee.role, blocked = employee.blocked) {
    if (role !== employee.role && !window.confirm(`Изменить роль ${employee.login}: ${roles[employee.role]} → ${roles[role]}?`)) return
    void run(async () => {
      await api('/api/v1/staff/{employee}', 'patch', { params: { employee: employee.id }, body: { role, blocked } })
    })
  }
  return <Panel title="Сотрудники">
    <form className="toolbar" onSubmit={event => {
      event.preventDefault()
      const form = event.currentTarget
      const data = new FormData(form)
      void run(async () => {
        const result = await api('/api/v1/staff', 'post', {
          body: { login: String(data.get('login')), role: data.get('role') as keyof typeof roles },
        })
        form.reset()
        return result
      })
    }}>
      <label>Новый логин <input name="login" required pattern="[a-z][a-z0-9._\-]{1,63}"/></label>
      <label>Роль <select name="role">{Object.entries(roles).map(([role, label]) => <option value={role} key={role}>{label}</option>)}</select></label>
      <button className="primary" disabled={busy}>Создать аккаунт</button>
    </form>
    {password && <div role="status">
      <p>Передайте временный пароль сотруднику. После закрытия он будет недоступен.</p>
      <p><code>{password}</code> <button onClick={() => setPassword(undefined)}>Закрыть</button></p>
    </div>}
    <Problem error={error}/>
    <Content value={staff}>{employees => <div className="table-scroll" role="region" aria-label="Сотрудники и доступ" tabIndex={0}><table>
      <thead><tr><th>Логин</th><th>Роль</th><th>Доступ</th><th>Сессии и пароль</th></tr></thead>
      <tbody>{employees.map(employee => <tr key={employee.id}>
        <td>{employee.login}{employee.temporary && <small> · Требуется смена пароля</small>}</td>
        <td><select aria-label={`Роль ${employee.login}`} value={employee.role} disabled={busy}
          onChange={event => update(employee, event.target.value as keyof typeof roles)}>
          {Object.entries(roles).map(([role, label]) => <option value={role} key={role}>{label}</option>)}
        </select></td>
        <td><button disabled={busy} onClick={() => update(employee, employee.role, !employee.blocked)}>
          {employee.blocked ? 'Разблокировать' : 'Заблокировать'}
        </button></td>
        <td>{(['reset-password', 'revoke-sessions'] as const).map(operation => <button key={operation}
          disabled={busy} onClick={() => void run(() => api('/api/v1/staff/{employee}/{operation}', 'post', {
            params: { employee: employee.id, operation },
          }))}>{operation === 'reset-password' ? 'Сбросить пароль' : 'Отозвать сессии'}</button>)}</td>
      </tr>)}</tbody>
    </table></div>}</Content>
  </Panel>
}

type AuditQuery = {
  start?: string; end?: string; actor?: string; action?: string; entity?: string; result?: string
}

export function StaffAudit({ entity }: { entity?: string }) {
  const [query, setQuery] = useState<AuditQuery>({ entity })
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/staff-audit', 'get', {
    query: { ...query, offset, limit: 50 }, signal,
  }), [query, offset])
  const journal = useResource(load)
  return <Panel title={entity ? 'История пачки' : 'Журнал действий'}>
    {!entity && <form className="toolbar" onSubmit={event => {
      event.preventDefault()
      const data = new FormData(event.currentTarget)
      const value = (name: string) => String(data.get(name) || '') || undefined
      setOffset(0)
      setQuery({
        start: value('start') ? `${value('start')}T00:00:00+03:00` : undefined,
        end: value('end') ? `${value('end')}T00:00:00+03:00` : undefined,
        actor: value('actor'), action: value('action'), entity: value('entity'), result: value('result'),
      })
    }}>
      <label>С даты <input name="start" type="date"/></label>
      <label>До даты (исключая) <input name="end" type="date"/></label>
      <label>ID сотрудника <input name="actor"/></label>
      <label>Действие <select name="action"><option value="">Все</option>{Object.entries(actions).map(([action, label]) =>
        <option key={action} value={action}>{label}</option>)}</select></label>
      <label>ID объекта <input name="entity"/></label>
      <label>Результат <select name="result"><option value="">Все</option><option value="success">Успех</option><option value="denied">Отказ</option></select></label>
      <button className="primary">Применить</button>
    </form>}
    <Content value={journal}>{entries => <>
      <div className="table-scroll" role="region" aria-label="Записи журнала" tabIndex={0}><table>
        <thead><tr><th>Время (Москва)</th><th>Источник</th><th>Действие</th><th>Объект</th><th>Результат</th><th>Запрос</th></tr></thead>
        <tbody>{entries.map(entry => <tr key={entry.id}>
          <td>{timestamp.format(new Date(entry.occurred_at))}</td>
          <td title={entry.actor}>{entry.login ?? (entry.actor === 'system' ? 'Система' : entry.actor)}</td>
          <td>{actions[entry.action] ?? entry.action}</td><td>{entry.entity_id}</td>
          <td>{entry.result === 'success' ? 'Успех' : entry.result === 'denied' ? 'Отказ' : 'Ошибка'}
            {entry.details.uploaded !== undefined && <small> · Загружено {entry.details.uploaded}, принято {entry.details.accepted}, отклонено {entry.details.rejected}</small>}
          </td>
          <td>{entry.request_id ?? '—'}</td>
        </tr>)}</tbody>
      </table></div>
      {!entries.length && <p>Записей нет.</p>}
      <button disabled={!offset} onClick={() => setOffset(offset - 50)}>Назад</button>
      <button disabled={entries.length < 50} onClick={() => setOffset(offset + 50)}>Далее</button>
    </>}</Content>
  </Panel>
}

const loadModels = (signal: AbortSignal) => api('/api/v1/models', 'get', { signal })

export function ModelAdmin() {
  const models = useResource(loadModels)
  const [report, setReport] = useState<Schema<'EvaluationReport'>>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  async function run(version: string, operation: 'activate' | 'rollback' | 'report') {
    if (operation !== 'report' && !window.confirm(`Активная версия: ${models.data?.active ?? 'отсутствует'}. Сделать активной версию ${version}?`)) return
    setBusy(true)
    setError(undefined)
    try {
      if (operation === 'report') {
        setReport(await api('/api/v1/models/{version}/report', 'get', { params: { version } }))
      } else {
        await api('/api/v1/models/{version}/{operation}', 'post', { params: { version, operation } })
        models.refresh()
      }
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }
  return <Panel title="Модели прогноза визита">
    <Problem error={error}/>
    <Content value={models}>{data => <>
      {!data.active && <p>Прогноз недоступен. Активная версия отсутствует.</p>}
      {!data.versions.length && <p>Версии обучения отсутствуют.</p>}
      <div className="table-scroll" role="region" aria-label="Версии моделей" tabIndex={0}><table>
        <thead><tr><th>Версия</th><th>Алгоритм</th><th>Обучена (Москва)</th><th>Управление</th></tr></thead>
        <tbody>{data.versions.map(model => <tr key={model.version}>
          <td>{model.version}{model.version === data.active && <strong> · Активна</strong>}</td>
          <td>{model.algorithm}</td><td>{timestamp.format(new Date(model.trained_at))}</td>
          <td><button disabled={busy} onClick={() => void run(model.version, 'report')}>Отчёт</button>
            {model.version !== data.active && <>
              <button disabled={busy} onClick={() => void run(model.version, 'activate')}>Активировать</button>
              <button disabled={busy} onClick={() => void run(model.version, 'rollback')}>Откатить на версию</button>
            </>}
          </td>
        </tr>)}</tbody>
      </table></div>
    </>}</Content>
    {report && <details open><summary>Отчёт оценки</summary>
      {report.status === 'fresh_period_unavailable' && <p>Оценка на свежем периоде недоступна.</p>}
      <pre>{JSON.stringify(report, null, 2)}</pre>
    </details>}
  </Panel>
}
