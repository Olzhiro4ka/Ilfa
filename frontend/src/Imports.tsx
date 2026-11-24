import { useCallback, useRef, useState } from 'react'
import { api, type Schema } from './api'
import { Content, Counts, label, Pages, pageSize, Panel, Problem, Table, time, useResource } from './ui'

const batchSize = 8
const fileLimit = 8 * 1024 * 1024
const active = (data: Schema<'Progress'>) => data.status !== 'uploading' && data.status !== 'failed'
  && (['queued', 'processing'].includes(data.status) || ['pending', 'refreshing'].includes(data.analytics_state))
const reportAvailable = (data: Schema<'Progress'>) => !['uploading', 'queued', 'processing'].includes(data.status)

function ImportReport({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => api('/api/v1/imports/{import_id}/report', 'get', {
    params: { import_id: id }, signal,
  }), [id])
  const report = useResource(load)
  return <Panel title="Причины в отчёте"><Content value={report}>{data => <Counts values={data.reason_counts}/>}</Content></Panel>
}

function FileReport({ id }: { id: string }) {
  const [offset, setOffset] = useState(0)
  const load = useCallback((signal: AbortSignal) => api('/api/v1/imports/{import_id}/files', 'get', {
    params: { import_id: id }, query: { offset, limit: pageSize }, signal,
  }), [id, offset])
  const files = useResource(load)
  return <Panel title="Отчёт по файлам"><Content value={files}>{data => <>
    <Table headings={['Идентификатор файла', 'Статус', 'Причина']} rows={data.items.map(item => ({
      key: item.file_id, cells: [item.file_id, label(item.status), item.reason_code ? label(item.reason_code) : '—'],
    }))}/>
    <Pages offset={offset} total={data.total} change={setOffset}/>
  </>}</Content></Panel>
}

function Batch({ id }: { id: string }) {
  const load = useCallback((signal: AbortSignal) => api('/api/v1/imports/{import_id}', 'get', {
    params: { import_id: id }, signal,
  }), [id])
  const status = useResource(load, active)
  return <>
    <Panel title="Состояние пачки"><Content value={status}>{data => <>
      <dl className="facts"><div><dt>Импорт</dt><dd>{label(data.status)}</dd></div>
        <div><dt>Обновление аналитики</dt><dd>{label(data.analytics_state)}</dd></div>
        <div><dt>Обработано файлов</dt><dd>{data.total - data.pending} из {data.total}</dd></div></dl>
      {data.total > 0 && <progress aria-label="Прогресс обработки" max={data.total} value={data.total - data.pending}/>}
      <Counts values={{ imported: data.imported, duplicate: data.duplicate, rejected: data.rejected, needs_review: data.needs_review }}/>
      <button onClick={status.refresh}>Обновить статус</button>
    </>}</Content></Panel>
    {status.data && reportAvailable(status.data) && <><FileReport id={id}/><ImportReport id={id}/></>}
  </>
}

export function Imports() {
  const [files, setFiles] = useState<File[]>([])
  const [ignored, setIgnored] = useState(0)
  const [uploaded, setUploaded] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  const [id, setId] = useState('')
  const [selected, setSelected] = useState('')
  const [offset, setOffset] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  const loadHistory = useCallback((signal: AbortSignal) => api('/api/v1/imports', 'get', {
    query: { offset, limit: pageSize }, signal,
  }), [offset])
  const history = useResource(loadHistory)

  async function upload() {
    setBusy(true)
    setError(undefined)
    try {
      let batch = id
      if (!batch) {
        const created = await api('/api/v1/imports', 'post', {})
        batch = created.import_id
        setId(batch)
        setSelected(batch)
      }
      for (let start = uploaded; start < files.length; start += batchSize) {
        const part = files.slice(start, start + batchSize)
        const body = new FormData()
        for (const file of part) body.append('files', file)
        await api('/api/v1/imports/{import_id}/files', 'post', { params: { import_id: batch }, body })
        setUploaded(start + part.length)
      }
      await api('/api/v1/imports/{import_id}/finalize', 'post', { params: { import_id: batch } })
      setSelected(batch)
      setId('')
      setUploaded(0)
      setFiles([])
      setIgnored(0)
      if (input.current) input.current.value = ''
      history.refresh()
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }

  return <>
    <Panel title="Новая пачка">
      <form onSubmit={event => { event.preventDefault(); void upload() }}>
        <label>Файлы XLS <input ref={input} type="file" accept=".xls" multiple disabled={busy || !!id}
          onChange={event => {
            const selection = Array.from(event.target.files ?? [])
            const supported = selection.filter(file => /\.xls$/i.test(file.name) && file.size <= fileLimit)
            setFiles(supported)
            setIgnored(selection.length - supported.length)
            setError(undefined)
          }}/></label>
        <p>До 8 МиБ на файл. Файлы отправляются группами по восемь.</p>
        {ignored > 0 && <p role="alert">Исключено из загрузки: {ignored}. Принимаются файлы .xls размером до 8 МиБ.</p>}
        {(busy || id) && <p role="status">Загружено {uploaded} из {files.length}</p>}
        <Problem error={error}/>
        <button className="primary" disabled={busy || !files.length}>{busy ? 'Отправка…' : id ? 'Продолжить импорт' : 'Загрузить и запустить импорт'}</button>
      </form>
    </Panel>
    {selected && <Batch key={`${selected}-${id}`} id={selected}/>}
    <Panel title="История импортов"><button onClick={history.refresh}>Обновить список</button>
      <Content value={history}>{data => <>
        <Table headings={['Создан', 'Импорт', 'Аналитика', 'Файлы']} rows={data.items.map(item => ({
          key: item.import_id, cells: [<button className="link" aria-expanded={selected === item.import_id}
            onClick={() => setSelected(selected === item.import_id ? '' : item.import_id)}>{time(item.created_at)}</button>,
          label(item.status), label(item.analytics_state), item.total],
        }))}/>
        <Pages offset={offset} total={data.total} change={setOffset}/>
      </>}</Content>
    </Panel>
  </>
}
