import { AudioLines, Headphones, Plus, Search, Settings } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import { Badge, Button, EmptyState, FileDropzone, Input, Masthead, Modal } from './components/ui'
import { MAX_AUDIO_BYTES, prepareRecording } from './calls/audio'
import { analyzeCall, callDate, initialSettings } from './calls/call-data'
import type { CallRecord } from './calls/call-data'
import { CallDetail } from './calls/CallDetail'
import { CallChat, SettingsDrawer } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import './calls/workspace.css'

const statusLabels = {
  ready: 'Разобран', processing: 'Анализируется', unavailable: 'Без анализа', error: 'Ошибка анализа',
} as const

function selectedFromHash() {
  const hash = window.location.hash
  if (!hash) return demoCall.id
  return hash.startsWith('#call/') ? hash.slice(6) : null
}

function CallLibrary({ calls, selected, onUpload }: { calls: CallRecord[]; selected: string | null; onUpload: () => void }) {
  const [query, setQuery] = useState('')
  const search = query.trim().toLocaleLowerCase('ru')
  const visible = calls.filter(({ title, fileName }) => `${title} ${fileName}`.toLocaleLowerCase('ru').includes(search))

  return (
    <aside className="call-library" aria-label="Журнал звонков">
      <div className="library-head">
        <div className="flex items-center gap-2"><h2 id="call-library-title" tabIndex={-1}>Звонки</h2><Badge variant="neutral">{calls.length}</Badge></div>
        <Button onClick={onUpload} aria-haspopup="dialog"><Plus className="size-4" aria-hidden="true" /> Добавить запись</Button>
      </div>
      <div className="library-search">
        <Search aria-hidden="true" className="size-4" />
        <Input type="search" aria-label="Поиск звонков" placeholder="Поиск по звонкам" value={query} onChange={(event) => setQuery(event.currentTarget.value)} />
      </div>
      <nav aria-label="Записи звонков" className="call-list">
        {visible.map((call) => (
          <a key={call.id} href={`#call/${call.id}`} className="call-link" aria-current={call.id === selected ? 'page' : undefined}>
            <span className="call-link-icon"><Headphones className="size-5" aria-hidden="true" /></span>
            <span className="min-w-0 space-y-1">
              <span className="block break-words font-bold">{call.title}</span>
              <span className="call-link-meta">
                {call.demo ? <span>Демо</span> : <time dateTime={call.date}>{callDate.format(new Date(call.date))}</time>}
                <span aria-hidden="true">·</span><span>{statusLabels[call.analysis.status]}</span>
              </span>
            </span>
          </a>
        ))}
        {!visible.length && <p className="px-2 py-4 text-sm text-muted" role="status">Звонки по этому запросу не найдены.</p>}
      </nav>
    </aside>
  )
}

function UploadDialog({ open, onClose, onAdd }: { open: boolean; onClose: () => void; onAdd: (file: File) => Promise<void> }) {
  const [files, setFiles] = useState<File[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function close() {
    if (!busy) onClose()
  }

  return (
    <Modal open={open} onClose={close} title="Добавить запись">
      <form className="space-y-4" onSubmit={async (event) => {
        event.preventDefault()
        if (!files[0] || busy) return
        setBusy(true)
        setError('')
        try { await onAdd(files[0]); onClose() }
        catch (problem) { setError(problem instanceof Error ? problem.message : 'Не удалось добавить запись.') }
        finally { setBusy(false) }
      }}>
        <p className="text-sm leading-relaxed text-muted">Выберите MP3 или WAV. WAV автоматически преобразуется в MP3 в этом браузере.</p>
        <FileDropzone files={files} onFilesChange={(next) => { setError(''); setFiles(next) }} accept=".mp3,.wav" maxBytes={MAX_AUDIO_BYTES} hint="Один файл до 30 МБ" disabled={busy} />
        {error && <p className="text-sm text-error" role="alert">{error}</p>}
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" onClick={close} disabled={busy}>Отмена</Button>
          <Button type="submit" loading={busy} disabled={!files.length}>{busy ? 'Подготовка записи…' : 'Добавить'}</Button>
        </div>
      </form>
    </Modal>
  )
}

export default function App() {
  const [calls, setCalls] = useState<CallRecord[]>([demoCall])
  const [selected, setSelected] = useState(selectedFromHash)
  const [settings, setSettings] = useState(initialSettings)
  const [dialog, setDialog] = useState<'settings' | 'upload' | 'chat' | null>(null)
  const [chats, setChats] = useState<Record<string, ChatMessage[]>>({})
  const recordingUrls = useRef(new Set<string>())
  const main = useRef<HTMLElement>(null)
  const previousSelection = useRef(selected)
  const call = calls.find(({ id }) => id === selected)

  useEffect(() => {
    function navigate() {
      setSelected(selectedFromHash())
      setDialog(null)
    }
    const urls = recordingUrls.current
    window.addEventListener('hashchange', navigate)
    return () => {
      window.removeEventListener('hashchange', navigate)
      urls.forEach((url) => URL.revokeObjectURL(url))
      urls.clear()
    }
  }, [])

  useEffect(() => {
    if (previousSelection.current === selected) return
    previousSelection.current = selected
    const target = call ? main.current : document.getElementById('call-library-title')
    target?.focus({ preventScroll: true })
    window.scrollTo(0, 0)
  }, [call, selected])

  async function addRecording(file: File) {
    const { blob, fileName, converted } = await prepareRecording(file)
    const id = `local-${crypto.randomUUID()}`
    const audio = URL.createObjectURL(blob)
    recordingUrls.current.add(audio)
    const title = fileName.replace(/\.mp3$/i, '').trim() || 'Запись звонка'
    setCalls((current) => [{ id, title, fileName, audio, date: new Date().toISOString(), converted, analysis: { status: 'processing' } }, ...current])
    window.location.hash = `call/${id}`
    toast.success(converted ? 'Запись добавлена и преобразована в MP3' : 'Запись добавлена')
    void analyzeCall(blob, settings).then((analysis) => {
      setCalls((current) => current.map((item) => item.id === id ? { ...item, analysis } : item))
    }).catch(() => {
      setCalls((current) => current.map((item) => item.id === id ? { ...item, analysis: { status: 'error', message: 'Не удалось обработать запись.' } } : item))
    })
  }

  return (
    <>
      <Masthead brand={(
        <a href="#calls" className="call-brand">
          <span><AudioLines className="size-5" aria-hidden="true" /></span>
          <strong>SkyNet</strong><span className="brand-context">Анализ звонков</span>
        </a>
      )}>
        <div className="flex items-center gap-2">
          {call && <Button variant="on-dark" className="settings-trigger lg:hidden" aria-haspopup="dialog" aria-label="Добавить запись" onClick={() => setDialog('upload')}><Plus className="size-4" aria-hidden="true" /></Button>}
          <Button variant="on-dark" className="settings-trigger" aria-haspopup="dialog" aria-label="Настройки" onClick={() => setDialog('settings')}>
            <Settings className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Настройки</span>
          </Button>
        </div>
      </Masthead>
      <div className={`call-workspace ${call ? 'has-selected-call' : ''}`}>
        <CallLibrary calls={calls} selected={call?.id ?? null} onUpload={() => setDialog('upload')} />
        <main ref={main} className="call-main" tabIndex={-1} aria-label="Разбор звонка">
          {call ? <CallDetail key={call.id} call={call} onChat={() => setDialog('chat')} /> : (
            <EmptyState icon={Headphones} title="Выберите звонок" description="Откройте запись из журнала, чтобы прослушать её и посмотреть разбор." />
          )}
        </main>
      </div>
      {dialog === 'upload' && <UploadDialog open onClose={() => setDialog(null)} onAdd={addRecording} />}
      <SettingsDrawer open={dialog === 'settings'} settings={settings} onClose={() => setDialog(null)} onSave={(next) => {
        setSettings(next)
        setDialog(null)
        toast.success('Настройки сохранены для этой сессии')
      }} />
      {call && <CallChat key={call.id} open={dialog === 'chat'} call={call} settings={settings} messages={chats[call.id] ?? []}
        onClose={() => setDialog(null)} onAppend={(message) => setChats((current) => ({ ...current, [call.id]: [...(current[call.id] ?? []), message] }))}
      />}
      <Toaster position="bottom-right" richColors closeButton containerAriaLabel="Уведомления SkyNet" toastOptions={{ closeButtonAriaLabel: 'Закрыть уведомление' }} />
    </>
  )
}
