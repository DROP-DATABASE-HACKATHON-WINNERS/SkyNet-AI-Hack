import { AudioLines, Headphones, Settings } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import { Button, EmptyState, FileDropzone, Input, Masthead, Modal } from './components/ui'
import { MAX_AUDIO_BYTES, prepareRecording } from './calls/audio'
import type { CallRecord } from './calls/call-data'
import { CallDetail } from './calls/CallDetail'
import type { CallPlayback } from './calls/CallDetail'
import { CallChat, SettingsDialog } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import demo from './calls/demo-call.json'
import { CallLibrary, initialLibraryView } from './calls/CallLibrary'
import { getRecording, listRecordings, openRecordingsWorkspace, storeRecording, validOperator } from './calls/recordings-api'
import type { OperatorIdentity, RecordingsAccess } from './calls/recordings-api'
import { ManagerPanel } from './calls/ManagerPanel'
import { ServerFolders } from './calls/ServerFolders'
import { WorkspacePanel } from './calls/WorkspacePanel'
import type { AnnotationEdit, Review } from './calls/review-api'
import { callPath, navigateTo, readRoute, RouteLink } from './routes'
import './calls/workspace.css'

function initialRoute() {
  if (window.location.pathname === '/') {
    const id = /^#call\/([A-Za-z0-9-]+)$/.exec(window.location.hash)?.[1]
    if (id) return readRoute(callPath(id))
  }
  return readRoute()
}
function initialDemoReview(): Review {
  return { summary: demo.summary, body: 'Локальный комментарий руководителя: уточните симптомы и согласуйте срок следующего контакта.',
    findings: demo.findings.map((finding, index) => ({ ...finding, kind: 'error', id: `demo-finding-${index}`, at: demo.transcript[finding.phrase].at, end: demo.transcript[finding.phrase].end })),
    dismissedFindings: [], marks: [] }
}
function readOperator(): OperatorIdentity {
  try {
    const value = JSON.parse(localStorage.getItem('skynet-operator-identity') ?? 'null')
    if (value && typeof value.id === 'string' && typeof value.name === 'string' && validOperator(value)) return value
  } catch { /* Browser storage is optional and never contains authentication. */ }
  return { id: '', name: '' }
}

function UploadDialog({ onClose, onAdd }: { onClose: () => void; onAdd: (file: File, operator: OperatorIdentity) => Promise<void> }) {
  const [files, setFiles] = useState<File[]>([])
  const [operator, setOperator] = useState(readOperator)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  return <Modal open onClose={() => { if (!busy) onClose() }} title="Добавить запись">
    <form className="grid gap-4" onSubmit={async event => {
      event.preventDefault()
      if (!files[0] || busy || !validOperator(operator)) return
      setBusy(true); setError('')
      try {
        const identity = { ...operator, name: operator.name.trim() }
        await onAdd(files[0], identity)
        try { localStorage.setItem('skynet-operator-identity', JSON.stringify(identity)) } catch { /* Non-secret convenience only. */ }
        onClose()
      } catch (problem) { setError(problem instanceof Error ? problem.message : 'Не удалось загрузить запись.') }
      finally { setBusy(false) }
    }}>
      <p className="text-sm text-muted">MP3 или WAV до 30 МиБ. WAV преобразуется в MP3 в браузере. Загрузка не означает успешный AI-анализ.</p>
      <label className="grid gap-2 text-sm font-semibold">Стабильный ID оператора
        <Input required maxLength={64} pattern="[A-Za-z0-9_\-]{1,64}" placeholder="operator-001" value={operator.id} disabled={busy} onChange={event => setOperator({ ...operator, id: event.target.value })} />
      </label>
      <label className="grid gap-2 text-sm font-semibold">Имя оператора (до 120 символов)
        <Input required maxLength={120} value={operator.name} disabled={busy} onChange={event => setOperator({ ...operator, name: event.target.value })} />
      </label>
      <p className="text-sm text-muted">Используйте один и тот же ID (1–64 символа: латинские буквы, цифры, _ или -) для всех звонков сотрудника. ID и имя — атрибуция, не учётная запись и не право доступа; только эти поля запоминаются на устройстве.</p>
      <FileDropzone files={files} onFilesChange={setFiles} accept=".mp3,.wav" maxBytes={MAX_AUDIO_BYTES} hint="Один файл до 30 МиБ" disabled={busy} />
      {error && <p className="text-sm text-error" role="alert">{error}</p>}
      <div className="flex gap-2 justify-end"><Button variant="outline" onClick={onClose} disabled={busy}>Отмена</Button><Button type="submit" loading={busy} disabled={!files.length || !validOperator(operator)}>Загрузить</Button></div>
    </form>
  </Modal>
}

export default function App() {
  const [calls, setCalls] = useState<CallRecord[]>([demoCall])
  const [route, setRoute] = useState(initialRoute)
  const [libraryView, setLibraryView] = useState(initialLibraryView)
  const [dialog, setDialog] = useState<'settings' | 'upload' | 'chat' | null>(null)
  const [access, setAccess] = useState<RecordingsAccess | null>(null)
  const [storageError, setStorageError] = useState('')
  const [recordError, setRecordError] = useState('')
  const [cursor, setCursor] = useState<string | null>(null)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
  const [demoReview, setDemoReview] = useState(initialDemoReview)
  const [demoChats, setDemoChats] = useState<ChatMessage[]>([])
  const playback = useRef<CallPlayback>(null)
  const main = useRef<HTMLElement>(null)
  const catalogSequence = useRef(0)
  const routeId = route.page === 'call' ? route.id : undefined
  const storedCall = calls.find(item => item.id === routeId)
  const call = storedCall?.demo && storedCall.analysis.status === 'ready' ? {
    ...storedCall, analysis: { status: 'ready' as const, result: { ...storedCall.analysis.result, summary: demoReview.summary, findings: demoReview.findings } },
  } : storedCall
  const hasDetails = Boolean(storedCall?.demo || storedCall?.transcript !== undefined)
  const canRead = Boolean(access?.unlocked || access?.publicAvailable)

  useEffect(() => {
    function updateRoute() { setRoute(readRoute()); setDialog(null); setRecordError('') }
    const initial = initialRoute()
    if (window.location.pathname === '/') window.history.replaceState(null, '', initial.page === 'call' ? callPath(initial.id) : '/calls')
    window.addEventListener('popstate', updateRoute)
    return () => window.removeEventListener('popstate', updateRoute)
  }, [])
  useEffect(() => {
    let mounted = true
    void openRecordingsWorkspace().then(next => { if (mounted) setAccess(next) })
      .catch(() => { if (mounted) setStorageError('Не удалось проверить доступ к журналу. Доступно локальное демо.') })
    return () => { mounted = false; catalogSequence.current++ }
  }, [])
  useEffect(() => { if (canRead) void loadCatalog() }, [canRead, access?.unlocked])
  useEffect(() => {
    if (!routeId || hasDetails || !canRead) return
    const controller = new AbortController()
    setRecordError('')
    void getRecording(routeId, controller.signal).then(record => {
      if (!controller.signal.aborted) setCalls(current => [...current.filter(item => item.id !== record.id), { ...record, transcript: record.transcript ?? null }])
    }).catch(problem => { if (!controller.signal.aborted) setRecordError(problem.message) })
    return () => controller.abort()
  }, [routeId, hasDetails, canRead, access?.unlocked])
  useEffect(() => { main.current?.focus({ preventScroll: true }); window.scrollTo(0, 0) }, [route])

  async function loadCatalog(next?: string) {
    const sequence = ++catalogSequence.current
    setLoadingCatalog(true); setStorageError('')
    try {
      const page = await listRecordings(next)
      if (sequence !== catalogSequence.current) return
      setCalls(current => {
        const merged = new Map(current.map(record => [record.id, record]))
        page.records.forEach(record => merged.set(record.id, { ...merged.get(record.id), ...record }))
        return [...merged.values()]
      })
      setCursor(page.cursor)
    } catch (problem) { if (sequence === catalogSequence.current) setStorageError(problem instanceof Error ? problem.message : 'Не удалось загрузить журнал.') }
    finally { if (sequence === catalogSequence.current) setLoadingCatalog(false) }
  }
  async function addRecording(file: File, operator: OperatorIdentity) {
    const prepared = await prepareRecording(file)
    const record = await storeRecording(prepared, operator)
    setCalls(current => [{ ...record, operatorId: operator.id, operatorName: operator.name }, ...current.filter(item => item.id !== record.id)])
    setLibraryView(initialLibraryView); navigateTo(callPath(record.id))
    toast.success('Аудиозапись сохранена. Состояние обработки доступно в рабочем пространстве.')
  }
  async function editDemo(change: AnnotationEdit) {
    setDemoReview(current => {
      if (change.action === 'add_mark') return { ...current, marks: [...current.marks, { id: crypto.randomUUID(), ranges: change.ranges }] }
      if (change.action === 'remove_mark') return { ...current, marks: current.marks.filter(item => item.id !== change.id) }
      if (change.action === 'dismiss_finding') {
        const item = current.findings.find(item => item.id === change.id)
        return item ? { ...current, findings: current.findings.filter(item => item.id !== change.id), dismissedFindings: [...current.dismissedFindings, item] } : current
      }
      const item = current.dismissedFindings.find(item => item.id === change.id)
      return item ? { ...current, dismissedFindings: current.dismissedFindings.filter(item => item.id !== change.id), findings: [...current.findings, item] } : current
    })
    return true
  }

  return <>
    <Masthead brand={<RouteLink href="/calls" className="call-brand"><span><AudioLines className="size-5" aria-hidden="true" /></span><strong>SkyNet</strong><span className="brand-context">Разбор звонков</span></RouteLink>}>
      <Button variant="on-dark" onClick={() => setDialog('settings')} aria-haspopup="dialog"><Settings className="size-4" aria-hidden="true" /> {access?.unlocked ? 'Настройки' : 'Открыть доступ'}</Button>
    </Masthead>
    <main ref={main} className={`call-workspace${route.page === 'library' ? ' workspace-library' : ''}`} tabIndex={-1}>
      {route.page === 'library' ? <CallLibrary calls={calls} view={libraryView} onViewChange={setLibraryView}
        onUpload={access?.unlocked ? () => setDialog('upload') : undefined}
        onMore={cursor && access?.unlocked ? () => void loadCatalog(cursor) : undefined}
        serverFolders={access?.unlocked ? <ServerFolders legacyRecords={calls.filter(item => !item.demo && !item.operatorId)} /> : undefined}
        loading={loadingCatalog} notice={storageError || (!access?.unlocked ? 'Доступны локальное синтетическое демо и разрешённые публичные записи. Закрытый журнал, папки и загрузка требуют код доступа.' : undefined)} /> :
        call ? <CallDetail key={call.id} call={call} playback={playback} onChat={() => setDialog('chat')}
          annotations={call.demo ? { review: demoReview, busy: false, edit: editDemo } : undefined}
          managerPanel={call.demo ? <ManagerPanel review={demoReview} onChange={setDemoReview} onJump={at => playback.current?.jump(at)} /> : undefined}
          workspace={!call.demo ? access?.unlocked ? <WorkspacePanel key={call.id} callId={call.id} chatOpen={dialog === 'chat'} onCloseChat={() => setDialog(null)} onJump={at => playback.current?.jump(at)} /> :
            <div className="call-section"><p>Публичное аудио можно прослушать. Серверные чат, разбор и решения доступны только после ввода кода.</p><Button variant="outline" onClick={() => setDialog('settings')}>Открыть доступ</Button></div> : undefined} /> :
          <div className="space-y-4"><EmptyState icon={Headphones} title={route.page === 'missing' ? 'Страница не найдена' : !recordError && (!access || canRead) ? 'Загружаем запись…' : 'Запись недоступна'} description={recordError || storageError || 'Для закрытой записи откройте доступ через настройки.'} /><RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink></div>}
    </main>
    {dialog === 'upload' && access?.unlocked && <UploadDialog onClose={() => setDialog(null)} onAdd={addRecording} />}
    {dialog === 'settings' && <SettingsDialog open access={access} onClose={() => setDialog(null)} onUnlock={setAccess} />}
    {call?.demo && <CallChat key={call.id} open={dialog === 'chat'} call={call} messages={demoChats} onClose={() => setDialog(null)} onAppend={message => setDemoChats(current => [...current, message])} />}
    {dialog === 'chat' && call && !call.demo && !access?.unlocked && <Modal open title="Закрытое рабочее пространство" onClose={() => setDialog(null)}><p className="mb-4">Публичность аудио не открывает приватную историю разбора.</p><Button onClick={() => setDialog('settings')}>Ввести код доступа</Button></Modal>}
    <Toaster position="bottom-right" richColors closeButton containerAriaLabel="Уведомления SkyNet" toastOptions={{ closeButtonAriaLabel: 'Закрыть уведомление' }} />
  </>
}
