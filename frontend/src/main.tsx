import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Overview, Patients } from './Analytics'
import { Imports } from './Imports'
import { InvitationDetail, InvitationQueue } from './Invitations'
import { InvitationReviews } from './InvitationReviews'
import { Campaigns, Messages } from './Messaging'
import { ModelAdmin, PasswordForm, StaffAdmin, StaffAudit, StaffLogin } from './Production'
import { Icon } from './Icons'
import { demoEmployees, employeeName } from './staff'
import { api, ApiError, type Schema } from './api'
import { Panel, Problem, Toast, useResource } from './ui'
import './style.css'

const sections = {
  overview: 'Обзор',
  imports: 'Данные и импорт',
  patients: 'Пациенты и сегменты',
  campaigns: 'Рассылки',
  messages: 'История отправок',
  help: 'Настройки и помощь',
  staff: 'Сотрудники',
  audit: 'Журнал действий',
} as const
type Section = keyof typeof sections
const navigation = Object.keys(sections) as Section[]
const currentSection = (): Section => navigation.find(item => '#' + item === location.hash.split('?')[0]) ?? 'overview'
const routeParams = () => new URLSearchParams(location.hash.split('?')[1])
const loadSession = (signal: AbortSignal) => api('/api/v1/session', 'get', { signal })
function Brand() {
  return <div className="brand">
    <span className="brand-full"><img src="/brand/ilfa.png" width="124" height="124" alt="ИЛЬФА"/></span>
    <img className="brand-compact" src="/brand/favicon.png" width="34" height="34" alt="ИЛЬФА"/>
    <span className="brand-caption">Кабинет клиники</span>
  </div>
}

function LoginArt() {
  return <picture className="login-art">
    <source media="(max-width: 700px)" srcSet="/brand/ceramic-wide.webp"/>
    <img src="/brand/ceramic.webp" alt="" width="960" height="1200" fetchPriority="high"/>
  </picture>
}

function ThemeToggle({ dark, toggle }: { dark: boolean; toggle: () => void }) {
  return <button type="button" className="theme-toggle" aria-pressed={dark} onClick={toggle}>
    <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
      <path d="M20.8 15.1A9 9 0 0 1 8.9 3.2 9 9 0 1 0 20.8 15.1Z"/>
    </svg>
    Тёмная тема
  </button>
}

const loadMode = (signal: AbortSignal) => api('/api/v1/session/mode', 'get', { signal })

function Login({ changed, theme }: { changed: () => void; theme: React.ReactNode }) {
  const mode = useResource(loadMode)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  return <main className="login"><div className="login-heading"><Brand/>{theme}</div>
    <LoginArt/>
    <section className="panel login-form"><h1>Вход в кабинет</h1>
      {mode.loading && !mode.data && <p role="status">Проверяем способ входа…</p>}
      {mode.data?.mode === 'staff' && <StaffLogin changed={changed}/>}
      {mode.data?.mode === 'external' && <p>Требуется вход через систему организации.</p>}
      <Problem error={mode.error} retry={mode.refresh}/>
      {mode.data?.mode === 'demo' && <>
        <p>Выберите демонстрационную учётную запись.</p>
        <form onSubmit={async event => {
          event.preventDefault()
          const employee = String(new FormData(event.currentTarget).get('employee'))
          setBusy(true)
          setError(undefined)
          try {
            await api('/api/v1/session/demo-login', 'post', { body: { employee_id: employee } })
            changed()
          } catch (failure) { setError(failure) } finally { setBusy(false) }
        }}>
          <label>Учётная запись <select name="employee" autoComplete="off">{demoEmployees.map(([id, name]) =>
            <option key={id} value={id}>{name}</option>
          )}</select></label>
          <Problem error={error}/>
          <button className="primary" disabled={busy}>{busy ? 'Вход…' : 'Войти'}</button>
        </form>
      </>}
  </section></main>
}

function Help({ session }: { session: Schema<'StaffSession'> }) {
  return <>
    <Panel title="Первый рабочий цикл"><ol className="workflow">
      <li><a href="#imports">Загрузите данные</a> и дождитесь публикации среза.</li>
      <li><a href="#patients">Проверьте пациентов</a> и действующие согласия на связь.</li>
      <li><a href="#campaigns">Подготовьте рассылку</a>, проверьте состав{session.local_demo ? ' и отдельно запустите демо-доставку' : ' и утвердите черновик'}.</li>
      <li><a href="#messages">Проверьте результаты</a> в истории отправок.</li>
    </ol></Panel>
    <Panel title="Доступ и статусы">
      <p>Ваша роль · {session.role === 'viewer' ? 'Только просмотр' : 'Работа с данными и рассылками'}</p>
      <p>Служебные события об импортах и кампаниях доступны на обзоре. Статусы сообщений пациентам доступны в истории отправок.</p>
      {session.local_demo && <p>Демо-провайдер имитирует обработку сообщений на синтетических данных.</p>}
    </Panel>
  </>
}

function Workspace({ session, changed, theme }: { session: Schema<'StaffSession'>; changed: () => void; theme: React.ReactNode }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [section, setSection] = useState(currentSection)
  const [params, setParams] = useState(routeParams)
  const campaign = params.get('campaign') ?? ''
  const patient = params.get('patient') ?? ''
  const message = params.get('message') ?? ''
  const invitationId = params.get('invitation') ?? ''
  const invitationArchive = params.has('invitation_history')
  const campaignInvitations = params.get('invitations') === 'a05'
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const canEdit = session.role !== 'viewer'
  const pageTitle = section === 'patients' && canEdit && patient ? 'Карточка пациента' : sections[section]
  const canAdmin = session.production && session.role === 'admin'
  useEffect(() => {
    function navigate() {
      setMenuOpen(false)
      const next = currentSection()
      setSection(next)
      const nextParams = routeParams()
      setParams(nextParams)
      const hasDetail = canEdit && (
        (next === 'overview' && nextParams.has('invitation')) ||
        (next === 'messages' && nextParams.has('message'))
      )
      if (!hasDetail && (next !== section || next === 'overview' ||
        (next === 'patients' && (nextParams.get('patient') ?? '') !== patient))) {
        requestAnimationFrame(() => heading.current?.focus())
      }
    }
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [section, canEdit, patient])
  useEffect(() => { document.title = `${pageTitle} · Ильфа` }, [pageTitle])

  function selectCampaign(id: string) {
    if (id) location.hash = `messages?campaign=${encodeURIComponent(id)}`
    else location.hash = 'messages'
  }

  return <div className={section === 'overview' && !campaignInvitations && !invitationId ? 'layout dashboard' : 'layout'}>
    <a className="skip" href="#content" onClick={event => { event.preventDefault(); heading.current?.focus() }}>К содержимому</a>
    <aside className="sidebar" data-menu-open={menuOpen}>
      <a className="brand-link" href="#overview"><Brand/></a>
      <button className="menu-toggle" aria-expanded={menuOpen} aria-controls="sections account"
        onClick={() => setMenuOpen(!menuOpen)}>Разделы</button>
      <nav id="sections" aria-label="Разделы кабинета" onClick={event => {
        if (!window.dispatchEvent(new Event('ilfa-signout', { cancelable: true }))) event.preventDefault()
        else if (event.target instanceof Element && event.target.closest('a')?.hash === location.hash) {
          setMenuOpen(false)
          heading.current?.focus()
        }
      }}>{navigation.filter(key => canAdmin || (key !== 'staff' && key !== 'audit')).map(key => <a key={key} href={`#${key}`} aria-current={section === key ? 'page' : undefined}>
        <Icon name={key === 'staff' || key === 'audit' ? 'help' : key}/><span>{sections[key]}</span>
      </a>)}</nav>
      <div className="account" id="account">
        <div className="account-identity"><strong>{session.employee_login ?? employeeName(session.employee_id)}</strong>
          <small>{session.role === 'viewer' ? 'Наблюдатель' : session.role === 'admin' ? 'Администратор' : 'Сотрудник'}</small></div>
        {(session.local_demo || session.production) && <button className="link" disabled={busy} onClick={async () => {
          if (window.dispatchEvent(new Event('ilfa-signout', { cancelable: true }))) {
            setBusy(true)
            setError(undefined)
            try {
              await api(session.production ? '/api/v1/session/logout' : '/api/v1/session/demo-logout', 'post', {})
              changed()
            } catch (failure) { setError(failure) } finally { setBusy(false) }
          }
        }}>Выйти</button>}
        <Problem error={error}/>
      </div>
    </aside>
    <main id="content">
      <header className="page-heading"><h1 ref={heading} tabIndex={-1}>{pageTitle}</h1>
        <div className="page-tools">{session.local_demo && <span className="demo">Демо-режим</span>}{theme}</div>
      </header>
      {section === 'overview' && (campaignInvitations
        ? <>
          <p><a href="#overview">К обзору</a></p>
          <InvitationReviews canEdit={canEdit} production={session.production}/>
        </>
        : invitationId && !canEdit
          ? <Panel title="Доступ к приглашениям">
            <p>Проверка приглашений доступна сотрудникам с правом отправки.</p>
            <a href="#overview">К обзору</a>
          </Panel>
          : <>
            {canEdit && <div className="invitation-workspace" data-detail={Boolean(invitationId)}>
              <div className="invitation-queue">
                <InvitationQueue key={String(invitationArchive)} archive={invitationArchive} selected={invitationId}/>
              </div>
              {invitationId && <InvitationDetail key={invitationId} id={invitationId} archive={invitationArchive} production={session.production}/>}
            </div>}
            {!invitationId && <>
              {canEdit && <div className="overview-links"><a href="#overview?invitations=a05">Индивидуальные приглашения A05</a>
                <a href="#clinic-analytics" onClick={event => {
                  event.preventDefault()
                  document.getElementById('clinic-analytics')?.focus()
                }}>К показателям клиники</a></div>}
              <Overview employeeId={session.employee_id} canEdit={canEdit}/>
            </>}
          </>)}
      {section === 'imports' && <Imports canEdit={canEdit} canAudit={canAdmin}/>}
      {section === 'patients' && (canEdit ? <Patients patient={patient} fromInvitations={campaignInvitations}/> : <Panel title="Доступ к карточкам">
        <p>Карточки и поиск по пациентам доступны сотрудникам. На обзоре доступны сводные данные о сегментах.</p>
        <a href="#overview">Перейти к обзору</a>
      </Panel>)}
      {section === 'campaigns' && <Campaigns production={session.production} canEdit={canEdit} showMessages={selectCampaign}/>}
      {section === 'messages' && <Messages id={campaign} messageId={message} select={selectCampaign} canEdit={canEdit}/>}
      {section === 'staff' && canAdmin && <><StaffAdmin/><ModelAdmin/></>}
      {section === 'audit' && canAdmin && <StaffAudit/>}
      {(section === 'staff' || section === 'audit') && !canAdmin && <Panel title="Доступ ограничен">
        <p>Этот раздел доступен администратору рабочего кабинета.</p>
        <a href="#overview">Вернуться к обзору</a>
      </Panel>}
      {section === 'help' && <>
        {session.production && <Panel title="Смена пароля"><PasswordForm changed={changed}/></Panel>}
        <Help session={session}/>
      </>}
      {session.production && section === 'messages' &&
        <p role="status">Канал доставки не настроен.</p>}
      <Toast/>
    </main>
  </div>
}

function App() {
  const [generation, setGeneration] = useState(0)
  const [dark, setDark] = useState(() => {
    let saved: string | null = null
    try { saved = localStorage.getItem('ilfa-theme') } catch { /* Browser preference is optional. */ }
    return saved === 'dark' || (saved !== 'light' && matchMedia('(prefers-color-scheme: dark)').matches)
  })
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
    const canvas = getComputedStyle(document.documentElement).getPropertyValue('--canvas').trim()
    document.querySelector('meta[name=theme-color]')?.setAttribute('content', canvas)
  }, [dark])

  function toggleTheme() {
    try { localStorage.setItem('ilfa-theme', dark ? 'light' : 'dark') } catch { /* Browser preference is optional. */ }
    setDark(!dark)
  }

  return <SessionGate key={generation} changed={() => setGeneration(value => value + 1)}
    theme={<ThemeToggle dark={dark} toggle={toggleTheme}/>}/>
}

function SessionGate({ changed, theme }: { changed: () => void; theme: React.ReactNode }) {
  const session = useResource(loadSession)
  if (session.data?.password_change_required) return <main className="login">
    <div className="login-heading"><Brand/>{theme}</div>
    <LoginArt/>
    <section className="panel login-form"><h1>Задайте постоянный пароль</h1>
      <PasswordForm changed={changed} temporary/>
    </section>
  </main>
  if (session.data) return <Workspace session={session.data} changed={changed} theme={theme}/>
  if (session.error instanceof ApiError && session.error.status === 401) return <Login changed={changed} theme={theme}/>
  return <main className="login"><Brand/>{session.loading && <p role="status">Проверяем подключение…</p>}
    <Problem error={session.error} retry={session.refresh}/></main>
}

createRoot(document.getElementById('root')!).render(<App/>)
