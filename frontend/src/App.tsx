import { AudioLines, Headphones, Settings } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import { Button, EmptyState, FileDropzone, Masthead, Modal } from './components/ui'
import { MAX_AUDIO_BYTES, prepareRecording } from './calls/audio'
import { analyzeCall, initialSettings } from './calls/call-data'
import type { CallRecord } from './calls/call-data'
import { CallDetail } from './calls/CallDetail'
import { CallChat, RecordingsAccessDialog, SettingsDialog } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import { CallLibrary, initialLibraryView } from './calls/CallLibrary'
import { getRecording, getRecordingsAccess, listRecordings, storeRecording } from './calls/recordings-api'
import type { RecordingsAccess } from './calls/recordings-api'
import { callPath, navigateTo, readRoute, RouteLink } from './routes'
import './calls/workspace.css'

function initialRoute() {
  if (window.location.pathname === '/') {
    const legacyId = /^#call\/([A-Za-z0-9-]+)$/.exec(window.location.hash)?.[1]
    if (legacyId) return readRoute(callPath(legacyId))
  }
  return readRoute()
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
        <p className="text-sm leading-relaxed text-muted">Выберите MP3 или WAV. WAV преобразуется в MP3 перед сохранением в закрытом журнале.</p>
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
  const [route, setRoute] = useState(initialRoute)
  const [libraryView, setLibraryView] = useState(initialLibraryView)
  const [settings, setSettings] = useState(initialSettings)
  const [dialog, setDialog] = useState<'settings' | 'upload' | 'chat' | 'access' | null>(null)
  const [chats, setChats] = useState<Record<string, ChatMessage[]>>({})
  const [access, setAccess] = useState<RecordingsAccess | null>(null)
  const [storageError, setStorageError] = useState('')
  const [recordError, setRecordError] = useState('')
  const [cursor, setCursor] = useState<string | null>(null)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
  const main = useRef<HTMLElement>(null)
  const previousRoute = useRef(route)
  const routeId = route.page === 'call' ? route.id : undefined
  const call = calls.find(({ id }) => id === routeId)
  const canReadRecordings = access?.unlocked || access?.publicAvailable

  useEffect(() => {
    function updateRoute() {
      setRoute(readRoute())
      setDialog(null)
    }
    const initial = initialRoute()
    if (window.location.pathname === '/') window.history.replaceState(null, '', initial.page === 'call' ? callPath(initial.id) : '/calls')
    window.addEventListener('popstate', updateRoute)
    return () => window.removeEventListener('popstate', updateRoute)
  }, [])

  useEffect(() => {
    void getRecordingsAccess().then(setAccess).catch(() => setStorageError('Не удалось проверить доступ к хранилищу.'))
  }, [])

  useEffect(() => {
    if (canReadRecordings) void loadCatalog()
  }, [canReadRecordings, access?.unlocked])

  useEffect(() => {
    if (!routeId || call || !canReadRecordings) return
    const controller = new AbortController()
    setRecordError('')
    void getRecording(routeId, controller.signal).then((record) => {
      setCalls((current) => current.some(({ id }) => id === record.id) ? current : [...current, record])
    }).catch((error: Error) => { if (!controller.signal.aborted) setRecordError(error.message) })
    return () => controller.abort()
  }, [canReadRecordings, access?.unlocked, call, routeId])

  useEffect(() => {
    if (previousRoute.current === route) return
    previousRoute.current = route
    main.current?.focus({ preventScroll: true })
    window.scrollTo(0, 0)
  }, [route])

  async function loadCatalog(next?: string) {
    setLoadingCatalog(true)
    setStorageError('')
    try {
      const page = await listRecordings(next)
      setCalls((current) => {
        const known = new Set(current.map(({ id }) => id))
        return [...current, ...page.records.filter(({ id }) => !known.has(id))].sort((a, b) => b.date.localeCompare(a.date))
      })
      setCursor(page.cursor)
    } catch (error) {
      setStorageError(error instanceof Error ? error.message : 'Не удалось загрузить записи.')
    } finally {
      setLoadingCatalog(false)
    }
  }

  async function addRecording(file: File) {
    const prepared = await prepareRecording(file)
    const stored = await storeRecording(prepared)
    const { id } = stored
    setCalls((current) => [{ ...stored, analysis: { status: 'processing' } }, ...current.filter((record) => record.id !== id)])
    setLibraryView(initialLibraryView)
    navigateTo(callPath(id))
    toast.success('Запись сохранена в журнале')
    void analyzeCall(prepared.blob, settings).then((analysis) => {
      setCalls((current) => current.map((item) => item.id === id ? { ...item, analysis } : item))
    }).catch(() => {
      setCalls((current) => current.map((item) => item.id === id ? { ...item, analysis: { status: 'error', message: 'Не удалось обработать запись.' } } : item))
    })
  }

  return (
    <>
      <Masthead brand={(
        <RouteLink href="/calls" className="call-brand">
          <span><AudioLines className="size-5" aria-hidden="true" /></span>
          <strong>SkyNet</strong><span className="brand-context">Анализ звонков</span>
        </RouteLink>
      )}>
        <div className="flex items-center gap-2">
          <Button variant="on-dark" className="settings-trigger" aria-haspopup="dialog" aria-label="Настройки" onClick={() => setDialog('settings')}>
            <Settings className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Настройки</span>
          </Button>
        </div>
      </Masthead>
      <main ref={main} className={`call-workspace${route.page === 'library' ? ' workspace-library' : ''}`} tabIndex={-1}>
        {route.page === 'library' ? <CallLibrary calls={calls} view={libraryView} onViewChange={setLibraryView}
          onUpload={access?.unlocked ? () => setDialog('upload') : undefined}
          onUnlock={access?.configured && !access.unlocked ? () => setDialog('access') : undefined}
          onMore={cursor && access?.unlocked ? () => void loadCatalog(cursor) : undefined}
          loading={loadingCatalog} notice={storageError || (access && !access.configured && !access.publicAvailable ? 'Хранилище записей ещё не настроено. Доступен демонстрационный звонок.' : undefined)} /> :
          call ? <CallDetail key={call.id} call={call} onChat={() => setDialog('chat')} /> : (
            <div className="space-y-4">
              <EmptyState icon={Headphones} title={route.page === 'call' && !recordError && canReadRecordings ? 'Загружаем звонок…' : 'Звонок недоступен'} description={recordError || (access?.configured && !access.unlocked && !canReadRecordings ? 'Откройте закрытый журнал по коду доступа.' : undefined)} />
              {route.page === 'call' && access?.configured && !access.unlocked && <Button onClick={() => setDialog('access')}>Открыть журнал</Button>}
              <RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink>
            </div>
          )}
      </main>
      {dialog === 'upload' && <UploadDialog open onClose={() => setDialog(null)} onAdd={addRecording} />}
      {dialog === 'access' && <RecordingsAccessDialog onClose={() => setDialog(null)} onUnlock={(next) => { setAccess(next); setDialog(null) }} />}
      <SettingsDialog open={dialog === 'settings'} settings={settings} onClose={() => setDialog(null)} onSave={(next) => {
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
