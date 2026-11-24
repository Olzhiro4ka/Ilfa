import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Overview, Patients } from './Analytics'
import { Imports } from './Imports'
import { Campaigns, Messages } from './Messaging'
import './style.css'

const sections = {
  overview: 'Обзор',
  imports: 'Импорт',
  patients: 'Пациенты и сегменты',
  campaigns: 'Кампании',
  messages: 'Сообщения и результаты',
}
type Section = keyof typeof sections
const navigation: { key: Section; icon: string }[] = [
  { key: 'overview', icon: '▥' },
  { key: 'imports', icon: '↑' },
  { key: 'patients', icon: '◎' },
  { key: 'campaigns', icon: '◈' },
  { key: 'messages', icon: '≡' },
]
const currentSection = (): Section => navigation.find(item => '#' + item.key === window.location.hash)?.key ?? 'overview'

function App() {
  const [section, setSection] = useState(currentSection)
  const [campaign, setCampaign] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    function navigate() {
      setSection(currentSection())
      requestAnimationFrame(() => heading.current?.focus())
    }
    window.addEventListener('hashchange', navigate)
    return () => window.removeEventListener('hashchange', navigate)
  }, [])
  useEffect(() => {
    document.title = `${sections[section]} · Ильфа`
  }, [section])

  function showMessages(id: string) {
    setCampaign(id)
    window.location.hash = 'messages'
  }

  return <div className="layout">
    <a className="skip" href="#content" onClick={event => { event.preventDefault(); heading.current?.focus() }}>К содержимому</a>
    <aside className="sidebar">
      <div className="brand"><span className="brand-mark" aria-hidden="true">И</span><div><strong>Ильфа</strong><small>Кабинет клиники</small></div></div>
      <nav aria-label="Разделы кабинета">{navigation.map(({ key, icon }) => <a key={key} href={`#${key}`} aria-current={section === key ? 'page' : undefined}>
        <span className="nav-icon" aria-hidden="true">{icon}</span>{sections[key]}
      </a>)}</nav>
      <p className="local-notice">Локальный вход: operator<br />Синтетическое демо · доставка без реальных сообщений</p>
    </aside>
    <main id="content">
      <header><h1 ref={heading} tabIndex={-1}>{sections[section]}</h1></header>
      {section === 'overview' && <Overview/>}
      {section === 'imports' && <Imports/>}
      {section === 'patients' && <Patients/>}
      {section === 'campaigns' && <Campaigns showMessages={showMessages}/>}
      {section === 'messages' && <Messages id={campaign} select={setCampaign}/>}
    </main>
  </div>
}

createRoot(document.getElementById('root')!).render(<App/>)
