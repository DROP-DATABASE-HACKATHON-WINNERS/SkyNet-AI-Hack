import { AudioLines, Headphones, Settings, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import { Button, EmptyState, FileDropzone, Masthead, Modal, Textarea } from './components/ui'
import { MAX_AUDIO_BYTES, prepareRecording } from './calls/audio'
import { initialSettings } from './calls/call-data'
import type { CallRecord } from './calls/call-data'
import { CallDetail } from './calls/CallDetail'
import type { CallPlayback } from './calls/CallDetail'
import { CallChat, SettingsDialog } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import { CallLibrary, initialLibraryView } from './calls/CallLibrary'
import { deleteRecording, getRecording, listRecordings, openRecordingsWorkspace, storeRecording } from './calls/recordings-api'
import type { RecordingsAccess } from './calls/recordings-api'
import { ManagerPanel, OperatorImportDialog } from './calls/ManagerPanel'
import { FeedbackDrawer, feedbackErrors } from './calls/FeedbackDrawer'
import { editReviewAnnotations, getReview, readMailSettings, rememberMailSettings, reviewChat, saveReview, sendFeedback } from './calls/review-api'
import type { AnnotationEdit, ChatAction, Draft, Review, ReviewWorkspace } from './calls/review-api'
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

function updateDemoCall(call: CallRecord, review: Review): CallRecord {
  if (!call.demo || call.analysis.status !== 'ready') return call
  return {
    ...call, priorityScore: review.priorityScore,
    analysis: { status: 'ready', result: { ...call.analysis.result, summary: review.summary, findings: review.findings } },
  }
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
        <p className="text-sm leading-relaxed text-muted">Выберите MP3 или WAV. WAV преобразуется в MP3 перед сохранением в журнале.</p>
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
  const [mail, setMail] = useState(readMailSettings)
  const [dialog, setDialog] = useState<'settings' | 'feedback-settings' | 'feedback' | 'upload' | 'chat' | 'operators' | 'summary' | 'delete' | null>(null)
  const [summaryFeedback, setSummaryFeedback] = useState('')
  const [actionError, setActionError] = useState('')
  const [chats, setChats] = useState<Record<string, ChatMessage[]>>({})
  const [access, setAccess] = useState<RecordingsAccess | null>(null)
  const [storageError, setStorageError] = useState('')
  const [recordError, setRecordError] = useState('')
  const [cursor, setCursor] = useState<string | null>(null)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
  const [reviewState, setReviewState] = useState<{ id: string; workspace: ReviewWorkspace; draft: Draft } | null>(null)
  const [reviewBusy, setReviewBusy] = useState(false)
  const playback = useRef<CallPlayback>(null)
  const main = useRef<HTMLElement>(null)
  const previousRoute = useRef(route)
  const routeId = route.page === 'call' ? route.id : undefined
  const call = calls.find(({ id }) => id === routeId)
  const managedCallId = access?.unlocked && call ? call.id : undefined
  const manager = reviewState?.id === managedCallId ? reviewState : null
  const routerCredentials = settings.model.trim() && settings.apiKey.trim()
    ? { model: settings.model.trim(), apiKey: settings.apiKey.trim() } : undefined
  const aiConfigured = Boolean(manager?.workspace.aiConfigured || access?.serverAI?.state === 'ready' || routerCredentials)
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
    void openRecordingsWorkspace().then(setAccess).catch(() => setStorageError('Не удалось открыть рабочее пространство.'))
  }, [])

  useEffect(() => {
    if (canReadRecordings && route.page === 'library') void loadCatalog()
  }, [canReadRecordings, access?.unlocked, route.page])

  useEffect(() => {
    if (!managedCallId) return
    let mounted = true
    void getReview(managedCallId).then(workspace => {
      if (!mounted) return
      setReviewState(current => {
        if (current?.id !== managedCallId) return { id: managedCallId, workspace, draft: workspace.review }
        const previous = current.workspace.review
        const draft = Object.fromEntries(Object.entries(current.draft).map(([key, value]) => [
          key, value === previous[key as keyof Review] ? workspace.review[key as keyof Review] : value,
        ])) as Draft
        return { id: managedCallId, workspace, draft }
      })
      if (managedCallId === demoCall.id) {
        setCalls(current => current.map(item => updateDemoCall(item, workspace.review)))
      }
    }).catch((error: Error) => { if (mounted) toast.error(error.message) })
    return () => { mounted = false }
  }, [managedCallId, call?.priorityScore])

  useEffect(() => {
    if (!routeId || routeId === demoCall.id || !canReadRecordings) return
    const controller = new AbortController()
    let next: ReturnType<typeof setTimeout> | undefined
    setRecordError('')
    function refresh() {
      if (!routeId) return
      void getRecording(routeId, controller.signal).then(record => {
        if (controller.signal.aborted) return
        setCalls(current => current.some(item => item.id === record.id)
          ? current.map(item => item.id === record.id ? { ...item, ...record } : item)
          : [...current, record])
        if (['queued', 'transcribing', 'analyzing', 'awaiting_ai', 'awaiting_roles'].includes(record.processingStage ?? '')) {
          next = setTimeout(refresh, 8_000)
        }
      }).catch((error: Error) => {
        if (!controller.signal.aborted) setRecordError(error.message)
      })
    }
    refresh()
    return () => { controller.abort(); clearTimeout(next) }
  }, [canReadRecordings, access?.unlocked, routeId])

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
        const merged = new Map(current.map((record) => [record.id, record]))
        page.records.forEach(record => merged.set(record.id, { ...merged.get(record.id), ...record }))
        return Array.from(merged.values())
      })
      setCursor(page.cursor)
    } catch (error) {
      setStorageError(error instanceof Error ? error.message : 'Не удалось загрузить записи.')
    } finally {
      setLoadingCatalog(false)
    }
  }

  function applyReview(id: string, review: Review) {
    setReviewState(current => current?.id === id ? {
      ...current,
      workspace: { ...current.workspace, review },
      draft: current.draft.corrections === current.workspace.review.corrections
        ? { ...current.draft, corrections: review.corrections } : current.draft,
    } : current)
    const operator = manager?.workspace.operators.find(item => item.id === review.operatorId)
    setCalls(current => current.map(item => {
      if (item.id !== id) return item
      if (item.demo) return updateDemoCall(item, review)
      return { ...item, operatorId: review.operatorId, operatorName: operator?.name, priorityScore: review.priorityScore }
    }))
  }

  async function runReviewChat(action: ChatAction, message: string, history: ChatMessage[], persistSummary = false) {
    if (!managedCallId) throw new Error('Рабочее пространство пока недоступно.')
    const id = managedCallId
    const result = await reviewChat(id, action, message, history, routerCredentials, persistSummary)
    if (result.review) applyReview(id, result.review)
    if (action === 'corrections' && result.review) {
      const corrections = result.review.corrections
      setReviewState(current => current?.id === id ? { ...current, draft: { ...current.draft, corrections } } : current)
    }
    if (action === 'summary' || action === 'feedback') {
      setReviewState(current => current?.id === id ? {
        ...current, draft: action === 'summary' ? { ...current.draft, summary: result.summary } : { ...current.draft, subject: result.subject, mailNote: result.body },
      } : current)
    }
    return result.answer
  }

  async function editAnnotations(edit: AnnotationEdit) {
    if (!manager || reviewBusy) return false
    setReviewBusy(true)
    try {
      applyReview(manager.id, await editReviewAnnotations(manager.id, edit))
      toast.success('Разметка сохранена')
      return true
    } catch (problem) {
      toast.error(problem instanceof Error ? problem.message : 'Не удалось сохранить разметку.')
      return false
    } finally {
      setReviewBusy(false)
    }
  }

  function openFeedback() {
    setDialog('feedback')
    const issues = call && manager
      ? feedbackErrors(call, { ...manager.workspace.review, corrections: manager.draft.corrections }) : []
    if (aiConfigured && issues.length > 0 && issues.every(item => !item.correction && !item.example)) {
      void updateReview('corrections')
    }
  }

  function openSummary(feedback = '') {
    setSummaryFeedback(feedback)
    setActionError('')
    setDialog('summary')
  }

  async function regenerateSummary() {
    if (!manager || reviewBusy || !summaryFeedback.trim()) return
    setReviewBusy(true)
    setActionError('')
    try {
      await runReviewChat('summary', summaryFeedback.trim(), [], true)
      setDialog(null)
      toast.success('Резюме с учётом комментария сохранено')
    } catch (problem) {
      setActionError(problem instanceof Error ? problem.message : 'Не удалось обновить резюме.')
    } finally {
      setReviewBusy(false)
    }
  }

  async function removeRecording() {
    if (!call?.canDelete || reviewBusy) return
    setReviewBusy(true)
    setActionError('')
    try {
      await deleteRecording(call.id)
      setCalls(current => current.filter(item => item.id !== call.id))
      setChats(current => Object.fromEntries(Object.entries(current).filter(([id]) => id !== call.id)))
      setDialog(null)
      navigateTo('/calls')
      toast.success('Запись удалена')
    } catch (problem) {
      setActionError(problem instanceof Error ? problem.message : 'Не удалось удалить запись.')
    } finally {
      setReviewBusy(false)
    }
  }

  async function updateReview(action: 'save' | 'send' | 'review' | 'corrections' | 'feedback', includeAudio = true) {
    if (!manager || reviewBusy) return
    setReviewBusy(true)
    try {
      if (action === 'review') {
        await runReviewChat('review', 'Найди ошибки и упущенные возможности по записи.', [])
      } else if (action === 'corrections') {
        await runReviewChat('corrections', 'Предложи исправленную реплику для каждой активной ошибки.', [])
      } else if (action === 'feedback') {
        await runReviewChat('feedback', 'Напиши короткое сопроводительное письмо к PDF с разбором звонка.', [])
      } else {
        const review = action === 'save' ? await saveReview(manager.id, manager.draft) : await sendFeedback(manager.id, mail, includeAudio)
        applyReview(manager.id, review)
        if (action === 'save') {
          setReviewState(current => current?.id === manager.id ? { ...current, draft: review } : current)
          toast.success('Черновик сохранён')
        }
        if (action === 'send' && review.delivery === 'sent') toast.success('Письмо отправлено')
      }
    } catch (problem) {
      toast.error(problem instanceof Error ? problem.message : 'Не удалось завершить действие.')
    } finally {
      setReviewBusy(false)
    }
  }

  async function addRecording(file: File) {
    const prepared = await prepareRecording(file)
    const stored = await storeRecording(prepared)
    const { id } = stored
    setCalls(current => [stored, ...current.filter(record => record.id !== id)])
    setLibraryView(initialLibraryView)
    navigateTo(callPath(id))
    toast.success('Запись сохранена в журнале')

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
          <Button variant="on-dark" onClick={() => navigateTo('/transcribe')}>Транскрибатор</Button>
          <Button variant="on-dark" className="settings-trigger" aria-haspopup="dialog" aria-label="Настройки" onClick={() => setDialog('settings')}>
            <Settings className="size-4" aria-hidden="true" /><span className="hidden sm:inline">Настройки</span>
          </Button>
        </div>
      </Masthead>
      <main ref={main} className={`call-workspace${route.page === 'library' ? ' workspace-library' : ''}`} tabIndex={-1}>
        {route.page === 'transcribe' ? <TranscriptionPage /> : route.page === 'library' ? <CallLibrary calls={calls} view={libraryView} onViewChange={setLibraryView}
          onUpload={access?.unlocked ? () => setDialog('upload') : undefined}
          onImport={access?.unlocked ? () => setDialog('operators') : undefined}
          onMore={cursor && access?.unlocked ? () => void loadCatalog(cursor) : undefined}
          loading={loadingCatalog} notice={storageError || (access && !access.configured && !access.publicAvailable ? 'Хранилище записей ещё не настроено. Доступен демонстрационный звонок.' : undefined)} /> :
          call ? <CallDetail key={call.id} call={call} playback={playback} onChat={() => setDialog('chat')}
            onDelete={call.canDelete && access?.unlocked ? () => { setActionError(''); setDialog('delete') } : undefined}
            annotations={manager ? { review: manager.workspace.review, busy: reviewBusy, edit: editAnnotations } : undefined}
            managerPanel={manager ? <ManagerPanel workspace={{ ...manager.workspace, aiConfigured }} draft={manager.draft} busy={reviewBusy}
              hasTranscript={Boolean(call.transcript?.length || call.demo)} onJump={at => playback.current?.jump(at)}
              transcript={call.transcript ?? (call.analysis.status === 'ready' ? call.analysis.result.transcript : null)}
              onChange={draft => setReviewState(current => current?.id === call.id ? { ...current, draft } : current)}
              onSave={() => void updateReview('save')} onReview={() => void updateReview('review')} onWrite={openFeedback}
              onRegenerateSummary={() => openSummary()} /> : undefined} /> : (
            <div className="space-y-4">
              <EmptyState icon={Headphones} title={route.page === 'call' && !recordError && (!access || canReadRecordings) ? 'Загружаем звонок…' : 'Звонок недоступен'} description={recordError || storageError || undefined} />
              <RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink>
            </div>
          )}
      </main>
      {dialog === 'upload' && <UploadDialog open onClose={() => setDialog(null)} onAdd={addRecording} />}
      {dialog === 'operators' && <OperatorImportDialog onClose={() => setDialog(null)} onImported={() => { setDialog(null); toast.success('Операторы загружены'); void loadCatalog() }} />}
      {dialog === 'summary' && <Modal open title="Перегенерировать резюме" onClose={() => { if (!reviewBusy) setDialog(null) }}>
        <form className="grid gap-4" onSubmit={event => { event.preventDefault(); void regenerateSummary() }}>
          <label className="grid gap-2 text-sm font-semibold">Комментарий руководителя
            <Textarea value={summaryFeedback} rows={4} maxLength={1600} required disabled={reviewBusy}
              placeholder="Что исправить, уточнить или выделить в резюме?" onChange={event => setSummaryFeedback(event.currentTarget.value)} />
          </label>
          {actionError && <p className="text-sm text-error" role="alert">{actionError}</p>}
          <Button type="submit" loading={reviewBusy} disabled={!summaryFeedback.trim()}>Обновить резюме</Button>
        </form>
      </Modal>}
      {dialog === 'delete' && call && <Modal open title="Удалить запись?" onClose={() => { if (!reviewBusy) setDialog(null) }}>
        <div className="grid gap-4">
          <p>Запись «{call.title}», её расшифровка и разбор будут удалены.</p>
          {actionError && <p className="text-sm text-error" role="alert">{actionError}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="outline" disabled={reviewBusy} onClick={() => setDialog(null)}>Отмена</Button>
            <Button loading={reviewBusy} onClick={() => void removeRecording()}><Trash2 className="size-4" /> Удалить запись</Button>
          </div>
        </div>
      </Modal>}
      {call && manager && (dialog === 'feedback' || dialog === 'feedback-settings') && <FeedbackDrawer key={`feedback:${call.id}`}
        open={dialog === 'feedback'} call={call}
        workspace={{ ...manager.workspace, aiConfigured }} draft={manager.draft} mail={mail} busy={reviewBusy}
        onClose={() => setDialog(null)} onMailSettings={() => setDialog('feedback-settings')}
        onChange={draft => setReviewState(current => current?.id === call.id ? { ...current, draft } : current)}
        onJump={at => playback.current?.jump(at)} onSave={() => void updateReview('save')} onSend={includeAudio => void updateReview('send', includeAudio)}
        onCorrections={() => void updateReview('corrections')} onGenerate={() => void updateReview('feedback')} />}
      <SettingsDialog open={dialog === 'settings' || dialog === 'feedback-settings'} settings={settings} mail={mail} workspaceId={access?.workspaceId} serverAI={access?.serverAI}
        onClose={() => setDialog(dialog === 'feedback-settings' ? 'feedback' : null)} onSaveMail={next => {
        setMail(next)
        try { rememberMailSettings(next) }
        catch { toast.info('Почта настроена для этой вкладки. Настройки браузера не сохранились.'); return }
        toast.success(next.provider ? 'Настройки почты сохранены' : 'Почтовый ящик отключён')
      }} onSave={(next) => {
        setSettings(next)
        setDialog(dialog === 'feedback-settings' ? 'feedback' : null)
        toast.success('Настройки сохранены для этой сессии')
      }} />
      {call && <CallChat key={`chat:${call.id}`} open={dialog === 'chat'} call={call} messages={chats[call.id] ?? []}
        onAction={manager && aiConfigured && (call.demo || call.transcript?.length) ? runReviewChat : undefined}
        onSummary={openSummary}
        annotationCount={manager ? manager.workspace.review.marks.length + manager.workspace.review.dismissedFindings.length : 0}
        onClose={() => setDialog(null)} onAppend={(message) => setChats((current) => ({ ...current, [call.id]: [...(current[call.id] ?? []), message] }))}
      />}
      <Toaster position="bottom-right" richColors closeButton containerAriaLabel="Уведомления SkyNet" toastOptions={{ closeButtonAriaLabel: 'Закрыть уведомление' }} />
    </>
  )
}
