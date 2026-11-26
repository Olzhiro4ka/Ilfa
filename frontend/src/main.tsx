import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Overview, Patients } from './Analytics'
import { Imports } from './Imports'
import { InvitationDetail, InvitationQueue } from './Invitations'
import { Campaigns, Messages } from './Messaging'
import { Icon } from './Icons'
import { demoEmployees, employeeName } from './staff'
import { api, ApiError, type Schema } from './api'
import { Panel, Problem, Toast, useResource } from './ui'
import './style.css'

const sections = {
  overview: ['Обзор', 'Состояние данных и последние рабочие события'],
  imports: ['Данные и импорт', 'Загрузите XLS и проверьте, когда обновится аналитика'],
  patients: ['Пациенты и сегменты', 'Найдите пациентов и изучите основания сегментации'],
  campaigns: ['Рассылки', 'Подготовьте и проверьте сообщения пациентам'],
  messages: ['История отправок', 'Отследите обработку и результаты демо-доставки'],
  help: ['Настройки и помощь', 'Рабочий порядок и сведения о доступе'],
} as const
type Section = keyof typeof sections
const navigation = Object.keys(sections) as Section[]
const currentSection = (): Section => navigation.find(item => '#' + item === location.hash.split('?')[0]) ?? 'overview'
const hashParams = () => new URLSearchParams(location.hash.split('?')[1])
const campaignParam = () => hashParams().get('campaign') ?? ''
const invitationLocation = () => ({ id: hashParams().get('invitation') ?? '', archive: hashParams().get('invitation_history') === '1' })
const loadSession = (signal: AbortSignal) => api('/api/v1/session', 'get', { signal })
function Brand() {
  return <div className="brand">
    <span className="brand-full"><img src="/brand/ilfa.png" alt="ИЛЬФА"/></span>
    <img className="brand-compact" src="/brand/favicon.png" alt="ИЛЬФА"/>
    <span>Кабинет клиники</span>
  </div>
}

function ThemeToggle({ dark, toggle }: { dark: boolean; toggle: () => void }) {
  return <button type="button" className="theme-toggle" aria-pressed={dark} onClick={toggle}>
    <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
      <path d="M20.8 15.1A9 9 0 0 1 8.9 3.2 9 9 0 1 0 20.8 15.1Z"/>
    </svg>
    Тёмная тема
  </button>
}

function Login({ changed, theme }: { changed: () => void; theme: React.ReactNode }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  return <main className="login"><div className="login-heading"><Brand/>{theme}</div><Panel title="Вход в кабинет">
    <p>Выберите учётную запись для работы с общим демонстрационным набором.</p>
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
      <label>Учётная запись <select name="employee">{demoEmployees.map(([id, name]) =>
        <option key={id} value={id}>{name}</option>
      )}</select></label>
      <Problem error={error}/>
      <button className="primary" disabled={busy}>{busy ? 'Вход…' : 'Войти'}</button>
    </form>
  </Panel></main>
}

function Help({ session }: { session: Schema<'StaffSession'> }) {
  return <>
    <Panel title="Первый рабочий цикл"><ol className="workflow">
      <li><a href="#imports">Загрузите данные</a> и дождитесь публикации среза.</li>
      <li><a href="#patients">Проверьте пациентов</a> и действующие согласия на связь.</li>
      <li><a href="#campaigns">Подготовьте рассылку</a>, проверьте состав и отдельно запустите демо-доставку.</li>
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
  const [section, setSection] = useState(currentSection)
  const [campaign, setCampaign] = useState(campaignParam)
  const [invitation, setInvitation] = useState(invitationLocation)
  const [error, setError] = useState<unknown>()
  const [busy, setBusy] = useState(false)
  const heading = useRef<HTMLHeadingElement>(null)
  const canEdit = session.role !== 'viewer'
  useEffect(() => {
    function navigate() {
      const next = currentSection()
      const nextInvitation = invitationLocation()
      setSection(next)
      setCampaign(campaignParam())
      setInvitation(nextInvitation)
      const review = next === 'overview' && canEdit && !!nextInvitation.id
      if (!review && (next !== section || next === 'overview')) {
        requestAnimationFrame(() => heading.current?.focus())
      }
    }
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [canEdit, section])
  useEffect(() => { document.title = `${sections[section][0]} · Ильфа` }, [section])

  function selectCampaign(id: string) {
    if (id) location.hash = `messages?campaign=${encodeURIComponent(id)}`
    else location.hash = 'messages'
  }

  return <div className="layout">
    <a className="skip" href="#content" onClick={event => { event.preventDefault(); heading.current?.focus() }}>К содержимому</a>
    <aside className="sidebar">
      <a className="brand-link" href="#overview"><Brand/></a>
      <nav aria-label="Разделы кабинета" onClick={event => {
        if (!window.dispatchEvent(new Event('ilfa-signout', { cancelable: true }))) event.preventDefault()
      }}>{navigation.map(key => <a key={key} href={`#${key}`} aria-current={section === key ? 'page' : undefined}>
        <Icon name={key}/><span>{sections[key][0]}</span>
      </a>)}</nav>
      <div className="account">
        <span>{employeeName(session.employee_id)}</span>
        {session.local_demo && <button className="link" disabled={busy} onClick={async () => {
          if (window.dispatchEvent(new Event('ilfa-signout', { cancelable: true }))) {
            setBusy(true)
            setError(undefined)
            try {
              await api('/api/v1/session/demo-logout', 'post', {})
              changed()
            } catch (failure) { setError(failure) } finally { setBusy(false) }
          }
        }}>Выйти</button>}
        <Problem error={error}/>
      </div>
    </aside>
    <main id="content">
      <header className="page-heading"><div><h1 ref={heading} tabIndex={-1}>{sections[section][0]}</h1><p>{sections[section][1]}</p></div>
        <div className="page-tools">{theme}{section !== 'campaigns' && <span className="demo">Демо-режим</span>}</div>
      </header>
      {section === 'overview' && (invitation.id
        ? canEdit
          ? <InvitationDetail key={invitation.id} id={invitation.id} archive={invitation.archive}/>
          : <Panel title="Доступ к приглашениям">
            <p>Проверка приглашений доступна сотрудникам с правом отправки.</p>
            <a href="#overview">К обзору</a>
          </Panel>
        : <>
          {canEdit && <InvitationQueue key={String(invitation.archive)} archive={invitation.archive}/>}
          <Overview employeeId={session.employee_id}/>
        </>)}
      {section === 'imports' && <Imports canEdit={canEdit}/>}
      {section === 'patients' && (canEdit ? <Patients canEdit/> : <Panel title="Доступ к карточкам">
        <p>Карточки и поиск по пациентам доступны сотрудникам. На обзоре доступны сводные данные о сегментах.</p>
        <a href="#overview">Перейти к обзору</a>
      </Panel>)}
      {section === 'campaigns' && <Campaigns canEdit={canEdit} showMessages={selectCampaign}/>}
      {section === 'messages' && <Messages id={campaign} select={selectCampaign} canEdit={canEdit}/>}
      {section === 'help' && <Help session={session}/>}
      <Toast/>
    </main>
  </div>
}

function App() {
  const [generation, setGeneration] = useState(0)
  const [dark, setDark] = useState(() => {
    const saved = localStorage.getItem('ilfa-theme')
    return saved === 'dark' || (saved !== 'light' && matchMedia('(prefers-color-scheme: dark)').matches)
  })
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
  }, [dark])

  function toggleTheme() {
    localStorage.setItem('ilfa-theme', dark ? 'light' : 'dark')
    setDark(!dark)
  }

  return <SessionGate key={generation} changed={() => setGeneration(value => value + 1)}
    theme={<ThemeToggle dark={dark} toggle={toggleTheme}/>}/>
}

function SessionGate({ changed, theme }: { changed: () => void; theme: React.ReactNode }) {
  const session = useResource(loadSession)
  if (session.data) return <Workspace session={session.data} changed={changed} theme={theme}/>
  if (session.error instanceof ApiError && session.error.status === 401) return <Login changed={changed} theme={theme}/>
  return <main className="login"><Brand/>{session.loading && <p role="status">Проверяем подключение…</p>}
    <Problem error={session.error} retry={session.refresh}/></main>
}

createRoot(document.getElementById('root')!).render(<App/>)
