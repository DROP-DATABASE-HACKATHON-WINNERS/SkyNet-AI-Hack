import { AudioLines, Headphones, Settings } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import { Button, EmptyState, Masthead, Modal } from './components/ui'
import { prepareRecording } from './calls/audio'
import type { CallRecord } from './calls/call-data'
import { CallDetail } from './calls/CallDetail'
import type { CallPlayback } from './calls/CallDetail'
import { CallChat, SettingsDialog } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import { CallLibrary, initialLibraryView } from './calls/CallLibrary'
import { getRecording, listRecordings, openRecordingsWorkspace, storeRecording } from './calls/recordings-api'
import type { OperatorIdentity, RecordingsAccess } from './calls/recordings-api'
import { RecordingUpload } from './calls/RecordingUpload'
import { ManagerPanel } from './calls/ManagerPanel'
import { FeedbackDrawer } from './calls/FeedbackDrawer'
import { createDemoReview, editDemoAnnotations } from './calls/review-api'
import { WorkspacePanel } from './calls/WorkspacePanel'
import type { Workspace, WorkspaceResult } from './calls/workspace-api'
import { callPath, navigateTo, readRoute, RouteLink } from './routes'
import { TranscriptionPage } from './calls/TranscriptionPage'
import './calls/workspace.css'

function initialRoute() {
  if (window.location.pathname === '/') {
    const legacyId = /^#call\/([A-Za-z0-9-]+)$/.exec(window.location.hash)?.[1]
    if (legacyId) return readRoute(callPath(legacyId))
  }
  return readRoute()
}

export default function App() {
  const [calls, setCalls] = useState<CallRecord[]>([demoCall])
  const [route, setRoute] = useState(initialRoute)
  const [libraryView, setLibraryView] = useState(initialLibraryView)
  const [dialog, setDialog] = useState<'settings' | 'feedback' | 'upload' | 'chat' | null>(null)
  const [demoReview, setDemoReview] = useState(createDemoReview)
  const [demoDecisions, setDemoDecisions] = useState<Workspace['decisions']>([])
  const [demoMessages, setDemoMessages] = useState<ChatMessage[]>([])
  const [access, setAccess] = useState<RecordingsAccess | null>(null)
  const [storageError, setStorageError] = useState('')
  const [recordError, setRecordError] = useState('')
  const [uploadedId, setUploadedId] = useState<string | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
  const playback = useRef<CallPlayback>(null)
  const main = useRef<HTMLElement>(null)
  const previousRoute = useRef(route)
  const routeId = route.page === 'call' ? route.id : undefined
  const storedCall = calls.find(({ id }) => id === routeId)
  const call: CallRecord | undefined = storedCall?.demo && storedCall.analysis.status === 'ready'
    ? { ...storedCall, analysis: { status: 'ready', result: { ...storedCall.analysis.result, summary: demoReview.summary, findings: demoReview.findings } } }
    : storedCall
  const serverWorkspace = Boolean(call && !call.demo && access?.unlocked)
  const canReadRecordings = Boolean(access?.unlocked || access?.publicAvailable)
  const accessNotice = !access ? 'Проверяем доступность рабочего пространства…' : access.unlocked
    ? 'Серверная сессия открыта. Доступность хранилища, базы и worker проверяется отдельно при обращении.'
    : access.publicAvailable ? 'Частная сессия недоступна. Доступны публичные записи и локальное демо; загрузка, история и решения отключены.'
    : 'Серверное рабочее пространство недоступно. Доступно только локальное демо.'

  useEffect(() => {
    function updateRoute() { setRoute(readRoute()); setDialog(null) }
    const initial = initialRoute()
    if (window.location.pathname === '/') window.history.replaceState(null, '', initial.page === 'call' ? callPath(initial.id) : '/calls')
    window.addEventListener('popstate', updateRoute)
    return () => window.removeEventListener('popstate', updateRoute)
  }, [])

  useEffect(() => {
    let mounted = true
    void openRecordingsWorkspace().then(next => { if (mounted) setAccess(next) })
      .catch(() => { if (mounted) setStorageError('Bootstrap и проверка существующей сессии недоступны. Работает только локальное демо.') })
    return () => { mounted = false }
  }, [])

  useEffect(() => {
    if (!canReadRecordings || route.page !== 'library') return
    const controller = new AbortController()
    void loadCatalog(undefined, controller.signal)
    return () => controller.abort()
  }, [canReadRecordings, access?.unlocked, route.page])

  useEffect(() => {
    setRecordError('')
    if (!routeId || routeId === demoCall.id || !canReadRecordings) return
    const controller = new AbortController()
    void getRecording(routeId, controller.signal).then(record => {
      if (!controller.signal.aborted) setCalls(current => current.some(item => item.id === record.id)
        ? current.map(item => item.id === record.id ? { ...item, ...record } : item) : [...current, record])
    }).catch(problem => { if (!controller.signal.aborted) setRecordError(problem.message) })
    return () => controller.abort()
  }, [canReadRecordings, access?.unlocked, routeId])

  useEffect(() => {
    if (previousRoute.current === route) return
    previousRoute.current = route
    main.current?.focus({ preventScroll: true }); window.scrollTo(0, 0)
  }, [route])

  async function loadCatalog(next?: string, signal?: AbortSignal) {
    setLoadingCatalog(true); setStorageError('')
    try {
      const page = await listRecordings(next, signal)
      if (signal?.aborted) return
      setCalls(current => {
        const merged = new Map(current.map(record => [record.id, record]))
        page.records.forEach(record => merged.set(record.id, { ...merged.get(record.id), ...record }))
        return Array.from(merged.values())
      })
      setCursor(page.cursor)
    } catch (problem) {
      if (!signal?.aborted) setStorageError(problem instanceof Error ? problem.message : 'Не удалось загрузить записи.')
    } finally { if (!signal?.aborted) setLoadingCatalog(false) }
  }

  async function addRecording(file: File, operator?: OperatorIdentity) {
    const stored = await storeRecording(await prepareRecording(file), operator)
    setUploadedId(stored.id)
    setCalls(current => [stored, ...current.filter(record => record.id !== stored.id)])
    setLibraryView(initialLibraryView); setDialog(null); navigateTo(callPath(stored.id))
    toast.success('Аудио сохранено. Готовность обработки смотрите в карточке.')
  }

  const demoResult: WorkspaceResult = {
    version: 1, summary: demoReview.summary,
    segments: demoCall.analysis.status === 'ready' ? demoCall.analysis.result.transcript.map((segment, index) => ({
      id: String(index), speaker: segment.speaker, text: segment.text, startMs: segment.at * 1000,
    })) : [],
    findings: [
      ...demoReview.findings.map(item => ({ id: item.id, text: `${item.title}. ${item.detail}`, recommendation: item.suggestedReply || item.improvement, segmentIds: [String(item.phrase)] })),
      ...demoReview.marks.map(mark => ({ id: mark.id, text: 'Ошибка отмечена вручную', recommendation: '', segmentIds: [...new Set(mark.ranges.map(range => String(range.phrase)))] })),
    ],
    feedback: null,
  }
  demoResult.feedback = demoResult.findings.flatMap(finding => {
    const decision = demoDecisions.filter(item => item.findingId === finding.id).at(-1)
    return decision && decision.decision !== 'reject' ? [decision.decision === 'edit' ? decision.text || '' : finding.recommendation] : []
  }).join('\n\n')

  return <>
    <Masthead brand={<RouteLink href="/calls" className="call-brand">
      <span><AudioLines className="size-5" aria-hidden="true" /></span><strong>SkyNet</strong><span className="brand-context">Анализ звонков</span>
    </RouteLink>}>
      <div className="flex items-center gap-2">
        <Button variant="on-dark" onClick={() => navigateTo('/transcribe')}>Транскрибатор</Button>
        <Button variant="on-dark" className="settings-trigger" aria-haspopup="dialog" aria-label="Состояние подключения" onClick={() => setDialog('settings')}><Settings className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Подключение</span></Button>
      </div>
    </Masthead>
    <main ref={main} className={`call-workspace${route.page === 'library' ? ' workspace-library' : ''}`} tabIndex={-1}>
      {route.page === 'transcribe' ? <TranscriptionPage available={Boolean(access?.unlocked)} onAdd={addRecording} /> : route.page === 'library' ? <CallLibrary calls={calls} view={libraryView} onViewChange={setLibraryView}
        onUpload={access?.unlocked ? () => setDialog('upload') : undefined} serverFolders={Boolean(access?.unlocked)}
        onMore={cursor && access?.unlocked ? () => void loadCatalog(cursor) : undefined} onRefresh={canReadRecordings ? () => void loadCatalog() : undefined}
        loading={loadingCatalog} notice={storageError || accessNotice} /> : call ? <>
          {recordError && <p className="text-sm text-error" role="alert">{recordError} Показаны ранее загруженные данные.</p>}
          <CallDetail key={call.id} call={call} playback={playback} onChat={() => setDialog('chat')} showTranscript={!serverWorkspace}
            annotations={call.demo ? { review: demoReview, busy: false, edit: async edit => { setDemoReview(current => editDemoAnnotations(current, edit)); return true } } : undefined}
            managerPanel={call.demo ? <ManagerPanel review={demoReview} onSummary={summary => setDemoReview(current => ({ ...current, summary }))}
              onJump={at => playback.current?.jump(at)} onFeedback={() => setDialog('feedback')} /> : serverWorkspace ? <WorkspacePanel key={call.id} callId={call.id} autoStart={uploadedId === call.id}
                chatOpen={dialog === 'chat'} onCloseChat={() => setDialog(null)} onJump={at => playback.current?.jump(at)} /> : undefined} />
          {!call.demo && !serverWorkspace && <p className="text-sm text-muted" role="status">{storageError || accessNotice}</p>}
        </> : <div className="space-y-4">
          <EmptyState icon={Headphones} title={!recordError && (!access || canReadRecordings) && !storageError ? 'Загружаем звонок…' : 'Звонок недоступен'} description={recordError || storageError || accessNotice} />
          <RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink>
        </div>}
    </main>
    {dialog === 'upload' && <Modal open onClose={() => setDialog(null)} title="Добавить запись"><RecordingUpload available={Boolean(access?.unlocked)} onAdd={addRecording} /></Modal>}
    {call?.demo && <FeedbackDrawer open={dialog === 'feedback'} result={demoResult} decisions={demoDecisions} local disabled={false}
      onClose={() => setDialog(null)} onJump={at => playback.current?.jump(at)} onDecide={(findingId, decision, text) => setDemoDecisions(current => [...current, { findingId, decision, text: text ?? null, resultVersion: 1 }])} />}
    <SettingsDialog open={dialog === 'settings'} access={access} onClose={() => setDialog(null)} />
    {call && !serverWorkspace && <CallChat key={`chat:${call.id}`} open={dialog === 'chat'} call={call} messages={call.demo ? demoMessages : []}
      onClose={() => setDialog(null)} onAppend={message => setDemoMessages(current => [...current, message])} />}
    <Toaster position="bottom-right" richColors closeButton containerAriaLabel="Уведомления SkyNet" toastOptions={{ closeButtonAriaLabel: 'Закрыть уведомление' }} />
  </>
}
