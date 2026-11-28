<<<<<<< HEAD
<<<<<<< HEAD
=======
>>>>>>> origin/main
import { AudioLines, Headphones, Settings } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Toaster, toast } from 'sonner'
import { Button, EmptyState, FileDropzone, Masthead, Modal } from './components/ui'
import { MAX_AUDIO_BYTES, prepareRecording } from './calls/audio'
import { analyzeCall, initialSettings } from './calls/call-data'
import type { CallRecord } from './calls/call-data'
import { CallDetail } from './calls/CallDetail'
<<<<<<< HEAD
import { CallChat, RecordingsAccessDialog, SettingsDialog } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import { CallLibrary, initialLibraryView } from './calls/CallLibrary'
import { getRecording, getRecordingsAccess, listRecordings, storeRecording } from './calls/recordings-api'
import type { RecordingsAccess } from './calls/recordings-api'
=======
import type { CallPlayback } from './calls/CallDetail'
import { CallChat, SettingsDialog } from './calls/CallDialogs'
import type { ChatMessage } from './calls/CallDialogs'
import { demoCall } from './calls/demo-call'
import { CallLibrary, initialLibraryView } from './calls/CallLibrary'
import { getRecording, listRecordings, openRecordingsWorkspace, storeRecording } from './calls/recordings-api'
import type { RecordingsAccess } from './calls/recordings-api'
import { ManagerPanel, OperatorImportDialog } from './calls/ManagerPanel'
import { FeedbackDrawer, feedbackErrors } from './calls/FeedbackDrawer'
import { editReviewAnnotations, getReview, readMailSettings, rememberMailSettings, reviewChat, saveReview, sendFeedback } from './calls/review-api'
import type { AnnotationEdit, ChatAction, Draft, Review, ReviewWorkspace } from './calls/review-api'
>>>>>>> origin/main
import { callPath, navigateTo, readRoute, RouteLink } from './routes'
import './calls/workspace.css'

function initialRoute() {
  if (window.location.pathname === '/') {
    const legacyId = /^#call\/([A-Za-z0-9-]+)$/.exec(window.location.hash)?.[1]
    if (legacyId) return readRoute(callPath(legacyId))
  }
  return readRoute()
}

<<<<<<< HEAD
=======
function updateDemoCall(call: CallRecord, review: Review): CallRecord {
  if (!call.demo || call.analysis.status !== 'ready') return call
  return {
    ...call, priorityScore: review.priorityScore,
    analysis: { status: 'ready', result: { ...call.analysis.result, summary: review.summary, findings: review.findings } },
  }
}

>>>>>>> origin/main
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
<<<<<<< HEAD
        <p className="text-sm leading-relaxed text-muted">Выберите MP3 или WAV. WAV преобразуется в MP3 перед сохранением в закрытом журнале.</p>
=======
        <p className="text-sm leading-relaxed text-muted">Выберите MP3 или WAV. WAV преобразуется в MP3 перед сохранением в журнале.</p>
>>>>>>> origin/main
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
<<<<<<< HEAD
  const [dialog, setDialog] = useState<'settings' | 'upload' | 'chat' | 'access' | null>(null)
=======
  const [mail, setMail] = useState(readMailSettings)
  const [dialog, setDialog] = useState<'settings' | 'feedback-settings' | 'feedback' | 'upload' | 'chat' | 'operators' | null>(null)
>>>>>>> origin/main
  const [chats, setChats] = useState<Record<string, ChatMessage[]>>({})
  const [access, setAccess] = useState<RecordingsAccess | null>(null)
  const [storageError, setStorageError] = useState('')
  const [recordError, setRecordError] = useState('')
  const [cursor, setCursor] = useState<string | null>(null)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
<<<<<<< HEAD
=======
  const [reviewState, setReviewState] = useState<{ id: string; workspace: ReviewWorkspace; draft: Draft } | null>(null)
  const [reviewBusy, setReviewBusy] = useState(false)
  const playback = useRef<CallPlayback>(null)
>>>>>>> origin/main
  const main = useRef<HTMLElement>(null)
  const previousRoute = useRef(route)
  const routeId = route.page === 'call' ? route.id : undefined
  const call = calls.find(({ id }) => id === routeId)
<<<<<<< HEAD
=======
  const managedCallId = access?.unlocked && call ? call.id : undefined
  const manager = reviewState?.id === managedCallId ? reviewState : null
  const routerCredentials = settings.provider === 'routerai' && settings.model.trim() && settings.apiKey.trim()
    ? { model: settings.model.trim(), apiKey: settings.apiKey.trim() } : undefined
  const aiConfigured = Boolean(manager?.workspace.aiConfigured || routerCredentials)
  const hasDetails = Boolean(call?.demo || call?.transcript !== undefined)
>>>>>>> origin/main
  const canReadRecordings = access?.unlocked || access?.publicAvailable

  useEffect(() => {
    function updateRoute() {
      setRoute(readRoute())
      setDialog(null)
<<<<<<< HEAD
=======
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { AudioLines, Check, ChevronDown, CircleHelp, FileAudio, Headphones, MessageSquareText, Search, Send, Sparkles, Upload, X } from 'lucide-react'
import { toast, Toaster } from 'sonner'

type Segment = { id: string; start_ms: number; end_ms: number; speaker: string; text: string; emotion: string; emotion_confidence?: number | null }
type Finding = { id: string; category: string; severity: string; confidence: number; title: string; explanation: string; impact: string; suggestion: string; evidence_ids: string[]; question_status?: string | null; status: string; manager_note: string }
type Message = { id: string; role: string; content: string }
type Call = { id: string; agent_name: string; customer_address?: string | null; source_file?: string | null; duration_seconds?: number | null; processing_status: string; processing_stage?: string | null; processing_error?: string | null; review_status: string; priority_score: number; priority_reasons: string[]; summary: string; final_feedback: string; finding_count: number; segments?: Segment[]; findings?: Finding[]; messages?: Message[] }
type Tariff = { code: string; name: string; speed: string; price_from: number; promo: boolean; promo_terms: string; availability: string }
type BusinessRole = 'unknown' | 'operator' | 'customer'
type Block1Word = { text: string; start_ms: number | null; end_ms: number | null; char_start: number | null; char_end: number | null; timing_status: string }
type Block1Result = { version: string | number; mode: string; duration_ms: number | null; utterances: { speaker_id: string | null; role: BusinessRole; text: string; start_ms: number | null; end_ms: number | null; sentences: { text: string; words: Block1Word[] }[] }[]; warnings: string[] }
const roleLabel: Record<BusinessRole, string> = { unknown: 'не определена', operator: 'оператор', customer: 'клиент' }
const hasTime = (ms: number | null | undefined): ms is number => typeof ms === 'number' && Number.isFinite(ms) && ms >= 0

const api = (path: string, init?: RequestInit) => fetch(path.startsWith('/api') || path === '/health' ? path : `/api${path}`, init)
const timecode = (ms: number) => `${Math.floor(ms / 60000).toString().padStart(2, '0')}:${Math.floor(ms / 1000 % 60).toString().padStart(2, '0')}`
const emotionLabel: Record<string, string> = { friendly: 'доброжелательно', neutral: 'нейтрально', angry: 'злость', irritated: 'раздражение', unknown: 'эмоция не определена' }
const speakerLabel: Record<string, string> = { operator: 'Оператор', client: 'Клиент', unknown: 'Говорящий не определён' }

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await api(path.startsWith('/api') ? path : `/api${path}`, init)
  const body = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(body.detail || `Ошибка запроса (${response.status})`)
  return body as T
}

function Block1Transcript({ callId, hasAudio, onSeek }: { callId: string; hasAudio: boolean; onSeek: (ms: number) => void }) {
  const [result, setResult] = useState<Block1Result | null>(null)
  const [state, setState] = useState<'idle' | 'loading' | 'ready' | 'unavailable' | 'error'>('idle')
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  async function fetchResult() {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    setState('loading'); setResult(null); setError('')
    try {
      const response = await api(`/calls/${encodeURIComponent(callId)}/block1`, { signal: controller.signal })
      if (controller.signal.aborted) return
      if (response.status === 404) { setState('unavailable'); return }
      if (!response.ok) throw new Error(`Не удалось загрузить Block 1 (${response.status})`)
      const data: Block1Result = await response.json()
      if (!Array.isArray(data.utterances) || !Array.isArray(data.warnings)) throw new Error('Некорректный ответ Block 1')
      if (controller.signal.aborted) return
      setResult(data); setState('ready')
    } catch (reason) {
      if (!controller.signal.aborted) { setError((reason as Error).message); setState('error') }
    }
  }

  return <section className="block1" aria-label="Пословный транскрипт Block 1">
    <div className="section-title"><div><h3>Пословный транскрипт · Block 1</h3><p>Голос — идентификатор участника, а не его бизнес-роль. Для перехода нажмите на слово с таймкодом.</p></div><button className="button button-secondary" disabled={state === 'loading'} onClick={() => void fetchResult()}>{state === 'idle' ? 'Загрузить Block 1' : state === 'loading' ? 'Загружаем…' : 'Обновить Block 1'}</button></div>
    <div role="status">{state === 'loading' && <p>Загружаем пословный транскрипт…</p>}{state === 'unavailable' && <p>Block 1 пока недоступен. Можно обновить позже; обычная расшифровка ниже остаётся доступной.</p>}{state === 'ready' && <p>Версия: {result?.version} · Режим: {result?.mode}{hasTime(result?.duration_ms) ? ` · Длительность: ${timecode(result.duration_ms)}` : ''}. Реплик: {result?.utterances.length}.</p>}</div>
    {state === 'error' && <p role="alert">{error}. Повторите загрузку кнопкой выше.</p>}
    {result && <>
      {result.warnings.length > 0 && <div className="block1-warnings"><b>Предупреждения</b><ul>{result.warnings.map((warning, index) => <li key={index}>{typeof warning === 'string' ? warning : JSON.stringify(warning)}</li>)}</ul></div>}
      {!result.utterances.length && <p>Реплик пока нет. Обычная расшифровка ниже остаётся доступной.</p>}
      <div className="transcript">{result.utterances.map((utterance, index) => <article className="block1-utterance" key={index}>
        <div className="utterance-meta"><b>Голос: {utterance.speaker_id || 'не определён'}</b><span>Роль: {roleLabel[utterance.role] ?? roleLabel.unknown}</span></div>
        {utterance.sentences.length ? utterance.sentences.map((sentence, sentenceIndex) => <p className="block1-sentence" key={sentenceIndex}>{sentence.words.length ? sentence.words.map((word, wordIndex) => <span key={wordIndex}>{hasAudio && hasTime(word.start_ms) ? <button type="button" className="word-seek" onClick={() => onSeek(word.start_ms!)} aria-label={`${word.text} — перейти к ${timecode(word.start_ms)}`} title={`Перейти к ${timecode(word.start_ms)}`}>{word.text}</button> : <span className="word-untimed" title={hasTime(word.start_ms) ? 'Аудиозапись недоступна' : 'Таймкод слова отсутствует'}>{word.text}</span>}{' '}</span>) : sentence.text}</p>) : <p>{utterance.text}</p>}
      </article>)}</div>
    </>}
  </section>
}

export default function App() {
  const [calls, setCalls] = useState<Call[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [callDetail, setCall] = useState<Call | null>(null)
  const call = callDetail?.id === selectedId ? callDetail : null
  const selectedIdRef = useRef(selectedId)
  selectedIdRef.current = selectedId
  const detailRequest = useRef(0)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [tariffs, setTariffs] = useState<Tariff[]>([])
  const [query, setQuery] = useState('')
  const [loading, setLoading] = useState(true)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [transcript, setTranscript] = useState('')
  const [audioFiles, setAudioFiles] = useState<File[]>([])
  const [transcriptMode, setTranscriptMode] = useState<'mixed' | 'separate'>('mixed')
  const [leftRole, setLeftRole] = useState<BusinessRole>('unknown')
  const [busy, setBusy] = useState(false)
  const [chatText, setChatText] = useState('')
  const [address, setAddress] = useState('')
  const [coverage, setCoverage] = useState('')
  const audioRef = useRef<HTMLAudioElement>(null)
  const uploadDialogRef = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    if (!uploadOpen) return
    const dialog = uploadDialogRef.current
    const opener = document.activeElement as HTMLElement | null
    dialog?.showModal()
    return () => { dialog?.close(); opener?.focus() }
  }, [uploadOpen])

  const refreshQueue = useCallback(async (search = query) => {
    const rows = await json<Call[]>(`/calls?q=${encodeURIComponent(search)}`)
    setCalls(rows)
    if (!selectedId && rows[0]) setSelectedId(rows[0].id)
  }, [query, selectedId])

  const loadCall = useCallback(async (id: string) => {
    if (!id || id !== selectedIdRef.current) return
    const sequence = ++detailRequest.current
    setDetailLoading(true); setDetailError('')
    try {
      const detail = await json<Call>(`/calls/${encodeURIComponent(id)}`)
      if (sequence !== detailRequest.current || id !== selectedIdRef.current) return
      setCall(detail)
      setAddress(detail.customer_address ?? '')
    } catch (error) {
      if (sequence === detailRequest.current && id === selectedIdRef.current) setDetailError((error as Error).message)
    } finally {
      if (sequence === detailRequest.current && id === selectedIdRef.current) setDetailLoading(false)
>>>>>>> origin/dima_a1_blok1
=======
>>>>>>> origin/main
    }
    const initial = initialRoute()
    if (window.location.pathname === '/') window.history.replaceState(null, '', initial.page === 'call' ? callPath(initial.id) : '/calls')
    window.addEventListener('popstate', updateRoute)
    return () => window.removeEventListener('popstate', updateRoute)
  }, [])

  useEffect(() => {
<<<<<<< HEAD
<<<<<<< HEAD
    void getRecordingsAccess().then(setAccess).catch(() => setStorageError('Не удалось проверить доступ к хранилищу.'))
=======
    void openRecordingsWorkspace().then(setAccess).catch(() => setStorageError('Не удалось открыть рабочее пространство.'))
>>>>>>> origin/main
  }, [])

  useEffect(() => {
    if (canReadRecordings) void loadCatalog()
  }, [canReadRecordings, access?.unlocked])

  useEffect(() => {
<<<<<<< HEAD
    if (!routeId || call || !canReadRecordings) return
    const controller = new AbortController()
    setRecordError('')
    void getRecording(routeId, controller.signal).then((record) => {
      setCalls((current) => current.some(({ id }) => id === record.id) ? current : [...current, record])
    }).catch((error: Error) => { if (!controller.signal.aborted) setRecordError(error.message) })
    return () => controller.abort()
  }, [canReadRecordings, access?.unlocked, call, routeId])
=======
    if (!managedCallId) return
    let mounted = true
    void getReview(managedCallId).then(workspace => {
      if (!mounted) return
      setReviewState({ id: managedCallId, workspace, draft: workspace.review })
      if (managedCallId === demoCall.id) {
        setCalls(current => current.map(item => updateDemoCall(item, workspace.review)))
      }
    }).catch((error: Error) => { if (mounted) toast.error(error.message) })
    return () => { mounted = false }
  }, [managedCallId])

  useEffect(() => {
    if (!routeId || hasDetails || !canReadRecordings) return
    const controller = new AbortController()
    setRecordError('')
    void getRecording(routeId, controller.signal).then((record) => {
      if (controller.signal.aborted) return
      setCalls((current) => current.some(({ id }) => id === record.id)
        ? current.map((item) => item.id === record.id ? { ...item, transcript: record.transcript ?? null } : item)
        : [...current, { ...record, transcript: record.transcript ?? null }])
    }).catch((error: Error) => { if (!controller.signal.aborted) setRecordError(error.message) })
    return () => controller.abort()
  }, [canReadRecordings, access?.unlocked, hasDetails, routeId])
>>>>>>> origin/main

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
<<<<<<< HEAD
        const known = new Set(current.map(({ id }) => id))
        return [...current, ...page.records.filter(({ id }) => !known.has(id))].sort((a, b) => b.date.localeCompare(a.date))
=======
        const merged = new Map(current.map((record) => [record.id, record]))
        page.records.forEach(record => merged.set(record.id, { ...merged.get(record.id), ...record }))
        return Array.from(merged.values())
>>>>>>> origin/main
      })
      setCursor(page.cursor)
    } catch (error) {
      setStorageError(error instanceof Error ? error.message : 'Не удалось загрузить записи.')
    } finally {
      setLoadingCatalog(false)
    }
  }

<<<<<<< HEAD
=======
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

  async function updateReview(action: 'save' | 'send' | 'review' | 'summary' | 'corrections' | 'feedback', includeAudio = true) {
    if (!manager || reviewBusy) return
    setReviewBusy(true)
    try {
      if (action === 'review') {
        await runReviewChat('review', 'Найди ошибки и упущенные возможности по записи.', [])
      } else if (action === 'summary') {
        await runReviewChat('summary', 'Обнови резюме разговора с учётом сохранённых правок к разметке.', [], true)
        toast.success('Резюме обновлено и сохранено')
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

>>>>>>> origin/main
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
<<<<<<< HEAD
          onUnlock={access?.configured && !access.unlocked ? () => setDialog('access') : undefined}
          onMore={cursor && access?.unlocked ? () => void loadCatalog(cursor) : undefined}
          loading={loadingCatalog} notice={storageError || (access && !access.configured && !access.publicAvailable ? 'Хранилище записей ещё не настроено. Доступен демонстрационный звонок.' : undefined)} /> :
          call ? <CallDetail key={call.id} call={call} onChat={() => setDialog('chat')} /> : (
            <div className="space-y-4">
              <EmptyState icon={Headphones} title={route.page === 'call' && !recordError && canReadRecordings ? 'Загружаем звонок…' : 'Звонок недоступен'} description={recordError || (access?.configured && !access.unlocked && !canReadRecordings ? 'Откройте закрытый журнал по коду доступа.' : undefined)} />
              {route.page === 'call' && access?.configured && !access.unlocked && <Button onClick={() => setDialog('access')}>Открыть журнал</Button>}
=======
          onImport={access?.unlocked ? () => setDialog('operators') : undefined}
          onMore={cursor && access?.unlocked ? () => void loadCatalog(cursor) : undefined}
          loading={loadingCatalog} notice={storageError || (access && !access.configured && !access.publicAvailable ? 'Хранилище записей ещё не настроено. Доступен демонстрационный звонок.' : undefined)} /> :
          call ? <CallDetail key={call.id} call={call} playback={playback} onChat={() => setDialog('chat')}
            annotations={manager ? { review: manager.workspace.review, busy: reviewBusy, edit: editAnnotations } : undefined}
            managerPanel={manager ? <ManagerPanel workspace={{ ...manager.workspace, aiConfigured }} draft={manager.draft} busy={reviewBusy}
              hasTranscript={Boolean(call.transcript?.length || call.demo)} onJump={at => playback.current?.jump(at)}
              onChange={draft => setReviewState(current => current?.id === call.id ? { ...current, draft } : current)}
              onSave={() => void updateReview('save')} onReview={() => void updateReview('review')} onWrite={openFeedback}
              onRegenerateSummary={() => void updateReview('summary')} /> : undefined} /> : (
            <div className="space-y-4">
              <EmptyState icon={Headphones} title={route.page === 'call' && !recordError && (!access || canReadRecordings) ? 'Загружаем звонок…' : 'Звонок недоступен'} description={recordError || storageError || undefined} />
>>>>>>> origin/main
              <RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink>
            </div>
          )}
      </main>
      {dialog === 'upload' && <UploadDialog open onClose={() => setDialog(null)} onAdd={addRecording} />}
<<<<<<< HEAD
      {dialog === 'access' && <RecordingsAccessDialog onClose={() => setDialog(null)} onUnlock={(next) => { setAccess(next); setDialog(null) }} />}
      <SettingsDialog open={dialog === 'settings'} settings={settings} onClose={() => setDialog(null)} onSave={(next) => {
        setSettings(next)
        setDialog(null)
        toast.success('Настройки сохранены для этой сессии')
      }} />
      {call && <CallChat key={call.id} open={dialog === 'chat'} call={call} settings={settings} messages={chats[call.id] ?? []}
=======
      {dialog === 'operators' && <OperatorImportDialog onClose={() => setDialog(null)} onImported={() => { setDialog(null); toast.success('Операторы загружены'); void loadCatalog() }} />}
      {call && manager && (dialog === 'feedback' || dialog === 'feedback-settings') && <FeedbackDrawer key={`feedback:${call.id}`}
        open={dialog === 'feedback'} call={call}
        workspace={{ ...manager.workspace, aiConfigured }} draft={manager.draft} mail={mail} busy={reviewBusy}
        onClose={() => setDialog(null)} onMailSettings={() => setDialog('feedback-settings')}
        onChange={draft => setReviewState(current => current?.id === call.id ? { ...current, draft } : current)}
        onJump={at => playback.current?.jump(at)} onSave={() => void updateReview('save')} onSend={includeAudio => void updateReview('send', includeAudio)}
        onCorrections={() => void updateReview('corrections')} onGenerate={() => void updateReview('feedback')} />}
      <SettingsDialog open={dialog === 'settings' || dialog === 'feedback-settings'} settings={settings} mail={mail}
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
      {call && <CallChat key={`chat:${call.id}`} open={dialog === 'chat'} call={call} settings={settings} messages={chats[call.id] ?? []}
        onAction={manager && (!call.demo || aiConfigured) ? runReviewChat : undefined}
        annotationCount={manager ? manager.workspace.review.marks.length + manager.workspace.review.dismissedFindings.length : 0}
>>>>>>> origin/main
        onClose={() => setDialog(null)} onAppend={(message) => setChats((current) => ({ ...current, [call.id]: [...(current[call.id] ?? []), message] }))}
      />}
      <Toaster position="bottom-right" richColors closeButton containerAriaLabel="Уведомления SkyNet" toastOptions={{ closeButtonAriaLabel: 'Закрыть уведомление' }} />
    </>
  )
<<<<<<< HEAD
=======
    let mounted = true
    Promise.all([json<Call[]>('/calls'), json<Tariff[]>('/tariffs')]).then(([rows, offers]) => {
      if (!mounted) return
      setCalls(rows); setTariffs(offers); setSelectedId(rows[0]?.id ?? '')
    }).catch((error: Error) => toast.error(error.message)).finally(() => mounted && setLoading(false))
    return () => { mounted = false }
  }, [])
  useEffect(() => {
    setCall(null); setTranscript(''); setAddress(''); setCoverage(''); setChatText('')
    if (selectedId) void loadCall(selectedId)
    return () => { detailRequest.current++ }
  }, [selectedId, loadCall])
  useEffect(() => {
    const timeout = window.setTimeout(() => void refreshQueue(query).catch(() => undefined), 250)
    return () => window.clearTimeout(timeout)
  }, [query, refreshQueue])

  const findings = call?.findings ?? []
  const transcriptById = useMemo(() => new Map((call?.segments ?? []).map((segment) => [segment.id, segment])), [call])
  const reload = async (id = selectedId) => { await refreshQueue(); if (id) await loadCall(id) }
  const seekTo = (ms: number) => {
    if (audioRef.current && hasTime(ms)) { audioRef.current.currentTime = ms / 1000; void audioRef.current.play().catch(() => undefined) }
  }
  const jumpTo = (segment: Segment) => seekTo(segment.start_ms)

  async function saveDecision(finding: Finding, decision: 'accepted' | 'edited' | 'rejected') {
    const note = decision === 'rejected' ? window.prompt('Почему снимаем замечание? Это поможет учесть решение в итоговом разборе.', finding.manager_note || '')
      : decision === 'edited' ? window.prompt('Уточните рекомендацию оператору.', finding.suggestion || '') : finding.manager_note
    if (decision === 'rejected' && note === null) return
    if (decision === 'edited' && note === null) return
    try {
      await json(`/findings/${finding.id}/decision`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision, note: decision === 'rejected' ? note ?? '' : '', suggestion: decision === 'edited' ? note ?? '' : undefined }) })
      await reload(); toast.success(decision === 'rejected' ? 'Замечание снято' : 'Решение сохранено')
    } catch (error) { toast.error((error as Error).message) }
  }

  async function completeReview() {
    if (!call) return
    try { await json(`/calls/${call.id}/review/complete`, { method: 'POST' }); await reload(); toast.success('Разбор сохранён') }
    catch (error) { toast.error((error as Error).message) }
  }

  async function askAgent(message = chatText) {
    if (!call || !message.trim()) return
    setBusy(true)
    try {
      await json(`/calls/${call.id}/chat`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message }) })
      setChatText(''); await loadCall(call.id)
    } catch (error) { toast.error((error as Error).message) } finally { setBusy(false) }
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (busy) return
    setBusy(true)
    try {
      let newest = ''
      if (audioFiles.length > 1) {
        const data = new FormData(); audioFiles.forEach((file) => data.append('files', file))
        const created = await json<Call[]>('/calls/batch', { method: 'POST', body: data }); newest = created[0]?.id ?? ''
      } else {
        const data = new FormData(); if (audioFiles[0]) data.append('file', audioFiles[0]); data.append('transcript', transcript); data.append('agent_name', 'Не указан')
        if (audioFiles[0]) {
          data.append('transcript_mode', transcriptMode)
          if (transcriptMode === 'separate') data.append('left_role', leftRole)
        }
        const created = await json<Call>('/calls', { method: 'POST', body: data }); newest = created.id
      }
      setUploadOpen(false); setAudioFiles([]); setTranscript(''); setTranscriptMode('mixed'); setLeftRole('unknown'); await refreshQueue(); if (newest) setSelectedId(newest)
      toast.success('Звонок добавлен в очередь')
    } catch (error) { toast.error((error as Error).message) } finally { setBusy(false) }
  }

  async function saveTranscript() {
    if (!call || !transcript.trim()) return
    const id = call.id
    setBusy(true)
    try {
      const updated = await json<Call>(`/calls/${call.id}/transcript`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ transcript }) })
      if (selectedIdRef.current === id) { detailRequest.current++; setDetailLoading(false); setDetailError(''); setCall(updated) }
      await refreshQueue(); toast.success('Расшифровка разобрана')
    } catch (error) { toast.error((error as Error).message) } finally { setBusy(false) }
  }

  async function checkAddress(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); const data = new FormData(); data.append('address', address)
    try { const result = await json<{ status: string; message?: string; offers: string[] }>('/tariffs/check', { method: 'POST', body: data }); setCoverage(result.status === 'available' ? `Доступны: ${result.offers.join(', ')}` : result.message ?? 'Подключение недоступно') }
    catch (error) { toast.error((error as Error).message) }
  }

  return <div className="workspace">
    <header className="topbar"><div className="brand"><span className="brand-mark"><Headphones size={21}/></span><span>SkyNet <b>QA</b></span></div><div className="topbar-right"><span className="live-dot"/> Рабочее место руководителя <button className="button button-primary" onClick={() => setUploadOpen(true)}><Upload size={16}/> Загрузить звонки</button></div></header>
    <section className="workspace-hero"><div><span className="eyebrow">Контроль качества · поддержка</span><h1>Разбор разговоров</h1><p>Найдите важный эпизод, проверьте вывод агента и сохраните конкретную обратную связь оператору.</p></div><div className="hero-stat"><strong>{calls.length}</strong><span>звонков в очереди</span></div></section>

    <main className="layout">
      <aside className="queue panel"><div className="panel-heading"><div><h2>Очередь звонков</h2><p>Сначала разговоры с возможными проблемами</p></div><span className="count-pill">{calls.length}</span></div><label className="search"><Search size={16}/><input aria-label="Поиск звонков" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Оператор или фраза"/></label>
        <div className="call-list">{loading ? <p className="empty-state">Загружаем звонки…</p> : calls.map((item) => <button key={item.id} className={`call-row ${selectedId === item.id ? 'selected' : ''}`} onClick={() => setSelectedId(item.id)}><span className={`priority priority-${item.priority_score > 30 ? 'high' : item.priority_score > 0 ? 'medium' : 'low'}`}/><span className="call-row-main"><strong>{item.agent_name}</strong><small>{item.source_file || (item.segments?.length ? 'Расшифровка готова' : 'Запись загружена')}</small><small>{item.priority_reasons?.[0] || 'Нужна проверка руководителя'}</small></span><span className="call-row-meta"><b>{item.finding_count}</b><small>замеч.</small></span></button>)}{!loading && !calls.length && <p className="empty-state">Звонков пока нет. Загрузите запись или начните с текста расшифровки.</p>}</div>
        <div className="queue-note"><CircleHelp size={16}/> Приоритет — подсказка агента, итоговую оценку задаёт руководитель.</div>
      </aside>

      <section className="review-column">{call ? <>
        <div className="panel call-header"><div><span className="eyebrow">Разговор · {call.review_status === 'reviewed' ? 'разбор сохранён' : 'ожидает решения'}</span><h2>{call.agent_name}</h2><p>{call.source_file || 'Учебный диалог'}{call.customer_address ? ` · ${call.customer_address}` : ''}</p></div><span className={`status-chip ${call.review_status === 'reviewed' ? 'done' : ''}`}>{call.review_status === 'reviewed' ? 'Готово' : call.processing_status === 'analysis_ready' ? 'Можно разбирать' : 'Ожидает расшифровки'}</span></div>
        <div className="panel processing-panel"><div className="section-title"><div role="status"><h3>Обработка записи</h3><p>Статус: <b>{call.processing_status}</b> · Этап: <b>{call.processing_stage || 'не указан'}</b></p><p>{detailLoading ? 'Обновляем состояние…' : 'Обновите состояние, чтобы проверить завершение обработки.'}</p></div><button className="button button-secondary" disabled={detailLoading} onClick={() => void loadCall(call.id)}>Обновить состояние</button></div>{call.processing_error && <p className="processing-note" role="status"><CircleHelp size={15}/>{call.processing_error}</p>}{detailError && <p role="alert">{detailError}. Попробуйте обновить ещё раз.</p>}</div>
        <div className="panel recording"><div className="section-title"><div><h3><AudioLines size={17}/> Запись и транскрипт</h3><p>Нажмите на таймкод, чтобы перейти к эпизоду</p></div></div>{call.source_file ? <audio key={call.id} aria-label="Запись разговора" ref={audioRef} controls preload="none" src={`/api/calls/${call.id}/audio`}/> : <div className="audio-empty"><FileAudio size={18}/> В демо-диалоге нет аудиофайла — можно проверить логику по расшифровке.</div>}
          <Block1Transcript key={call.id} callId={call.id} hasAudio={Boolean(call.source_file)} onSeek={seekTo}/>
          <h3 className="legacy-title">Обычная расшифровка</h3>
          {call.segments?.length ? <div className="transcript">{call.segments.map((segment) => <article className="utterance" key={segment.id}>{hasTime(segment.start_ms) ? <button className="timecode" disabled={!call.source_file} onClick={() => jumpTo(segment)} aria-label={`Перейти к ${timecode(segment.start_ms)}`}>{timecode(segment.start_ms)}</button> : <span className="timecode-missing">Нет времени</span>}<div className="utterance-body"><div className="utterance-meta"><b>{speakerLabel[segment.speaker] ?? segment.speaker}</b><span className={`emotion emotion-${segment.emotion}`}>{emotionLabel[segment.emotion] ?? emotionLabel.unknown}</span></div><p className={`utterance-text emotion-text-${segment.emotion}`}>{segment.text}</p></div></article>)}</div> : <div className="transcript-editor"><textarea aria-label="Ручная расшифровка" value={transcript} onChange={(event) => setTranscript(event.target.value)} placeholder={'00:00 Клиент: Здравствуйте, подскажите…\n00:04 Оператор: Добрый день!'} rows={5}/><button className="button button-primary" disabled={busy || !transcript.trim()} onClick={() => void saveTranscript()}><Sparkles size={16}/> Разобрать текст</button><small>Формат: необязательный таймкод, роль «Оператор» или «Клиент», реплика.</small></div>}
        </div>
        <div className="panel summary"><div className="section-title"><div><h3>Краткая выжимка</h3><p>Черновик по сохранённой расшифровке</p></div><button className="button button-soft" disabled={busy} onClick={() => void askAgent('Перегенерируй выжимку по расшифровке') }><Sparkles size={15}/> Перегенерировать</button></div><p>{call.summary || 'Выжимка появится после загрузки расшифровки.'}</p></div>
        <div className="panel findings"><div className="section-title"><div><h3>Эпизоды для проверки</h3><p>Откройте фрагменты и подтвердите, уточните или снимите замечание</p></div><span className="count-pill">{findings.filter((item) => item.status === 'proposed').length} на проверке</span></div>
          {findings.length ? findings.map((finding) => <article key={finding.id} className={`finding ${finding.status !== 'proposed' ? 'resolved' : ''}`}><div className="finding-heading"><span className={`category category-${finding.category}`}>{finding.category === 'fact' ? 'Факт' : finding.category === 'logic' ? 'Логика' : finding.category === 'timing' ? 'Своевременность' : 'Пропуск'}</span><span className="confidence">уверенность {Math.round(finding.confidence * 100)}%</span>{finding.status !== 'proposed' && <span className="resolved-label">{finding.status === 'rejected' ? 'Снято руководителем' : 'Подтверждено'}</span>}</div><h4>{finding.title}</h4><p>{finding.explanation}</p><div className="evidence">{finding.evidence_ids.map((id) => { const segment = transcriptById.get(id); return segment ? <button key={id} onClick={() => jumpTo(segment)}><span>{timecode(segment.start_ms)}</span> «{segment.text}»</button> : null })}</div><div className="coaching"><b>Что можно сделать в следующем разговоре</b><p>{finding.suggestion}</p></div>{finding.status === 'proposed' && <div className="decision-actions"><button className="button button-primary" onClick={() => void saveDecision(finding, 'accepted')}><Check size={15}/> Подтвердить</button><button className="button button-secondary" onClick={() => void saveDecision(finding, 'edited')}><MessageSquareText size={15}/> Уточнить</button><button className="button button-quiet" onClick={() => void saveDecision(finding, 'rejected')}><X size={15}/> Снять</button></div>}</article>) : <div className="empty-state finding-empty">Нет черновых замечаний. Руководитель может завершить разбор, если считает разговор удачным.</div>}
          {call.final_feedback && <div className="saved-feedback"><b>Итог для оператора</b><p>{call.final_feedback}</p></div>}<div className="review-footer"><span>Сохранённое решение обновит итоговый разбор.</span><button className="button button-primary" onClick={() => void completeReview()}><Check size={16}/> Сохранить разбор</button></div>
        </div>
      </> : <div className="panel empty-detail"><p role="status">{loading || detailLoading ? 'Загружаем рабочее место…' : 'Выберите звонок в очереди или загрузите новый.'}</p>{detailError && <p role="alert">{detailError}</p>}{selectedId && <button className="button button-secondary" disabled={detailLoading} onClick={() => void loadCall(selectedId)}>Обновить состояние</button>}</div>}</section>

      <aside className="side-column"><div className="panel assistant"><div className="assistant-title"><span><Sparkles size={16}/></span><div><h3>Помощник разбора</h3><small>Работает по этой расшифровке</small></div></div><div className="chat-messages">{call?.messages?.length ? call.messages.slice(-4).map((message) => <p key={message.id} className={`chat-bubble ${message.role}`}>{message.content}</p>) : <p className="chat-hint">Спросите про спорный эпизод или попросите обновить выжимку.</p>}</div><form className="chat-form" onSubmit={(event) => { event.preventDefault(); void askAgent() }}><input value={chatText} onChange={(event) => setChatText(event.target.value)} placeholder="Напишите вопрос…"/><button aria-label="Отправить" disabled={busy || !call}><Send size={16}/></button></form><button className="quick-action" disabled={busy || !call} onClick={() => void askAgent('Перегенерируй выжимку')}>Перегенерировать выжимку <ChevronDown size={14}/></button><small className="demo-label">Черновой помощник прототипа</small></div>
        <div className="panel tariff-panel"><div className="section-title"><div><h3>Тарифы из задания</h3><p>Акционные условия требуют проверки по адресу</p></div></div><form className="address-form" onSubmit={(event) => void checkAddress(event)}><input value={address} onChange={(event) => setAddress(event.target.value)} placeholder="Адрес подключения"/><button className="button button-secondary" disabled={!address.trim()}>Проверить</button></form>{coverage && <p className="coverage-result">{coverage}</p>}<div className="tariff-list">{tariffs.map((tariff) => <div className="tariff-row" key={tariff.code}><span><b>{tariff.name}</b><small>{tariff.speed}{tariff.promo ? ' · акция' : ''}</small></span><strong>{tariff.promo ? '' : 'от '}{tariff.price_from} ₽<small>/мес.</small></strong></div>)}</div><p className="tariff-disclaimer">Наличие в демо-справочнике не настроено: по неизвестному адресу система не утверждает, что тариф доступен.</p></div>
      </aside>
    </main>

    {uploadOpen && <dialog ref={uploadDialogRef} className="modal-backdrop" aria-labelledby="upload-title" onCancel={(event) => { event.preventDefault(); if (!busy) setUploadOpen(false) }} onClick={(event) => { if (!busy && event.target === event.currentTarget) setUploadOpen(false) }}><form className="upload-modal panel" aria-busy={busy} onSubmit={(event) => void upload(event)}><div className="modal-title"><div><span className="eyebrow">Новый разговор</span><h2 id="upload-title">Добавить звонки</h2></div><button type="button" disabled={busy} className="icon-button" onClick={() => setUploadOpen(false)} aria-label="Закрыть"><X size={19}/></button></div>
      <fieldset className="upload-fields" disabled={busy}>
        <label className="upload-drop"><Upload size={20}/><b>Выберите аудиофайлы</b><span>MP3, WAV, M4A, OGG или WEBM · до 100 МБ на запись</span><input type="file" aria-label="Аудиофайлы звонков" accept="audio/*,.mp3" multiple onChange={(event) => { setAudioFiles(Array.from(event.target.files ?? [])); setTranscriptMode('mixed'); setLeftRole('unknown') }}/></label>
        {audioFiles.length > 0 && <p className="selected-files" role="status">Выбрано файлов: {audioFiles.length}</p>}
        {audioFiles.length === 1 && <>
          <label className="form-label">Режим записи<select value={transcriptMode} aria-describedby="recording-mode-help" onChange={(event) => { setTranscriptMode(event.target.value as 'mixed' | 'separate'); setLeftRole('unknown') }}><option value="mixed">mixed — смешанная запись (по умолчанию)</option><option value="separate">separate — стороны записаны независимо</option></select></label>
          <p id="recording-mode-help" className="upload-help">mixed — общий звук, включая стерео с одинаковым звуком в обоих каналах. separate — один стереофайл, в котором левая и правая стороны разговора записаны независимо. Это не два файла.</p>
          {transcriptMode === 'separate' && <label className="form-label">Бизнес-роль левого канала (необязательно)<select value={leftRole} onChange={(event) => setLeftRole(event.target.value as BusinessRole)}><option value="unknown">Неизвестна</option><option value="operator">Оператор</option><option value="customer">Клиент</option></select></label>}
        </>}
        {audioFiles.length > 1 && <p className="upload-help" role="status">Каждый файл — отдельный звонок, а не сторона одного разговора. Пакетная загрузка использует mixed по умолчанию; выбор режима и роли канала для неё недоступен.</p>}
        {audioFiles.length <= 1 && <label className="form-label">Или вставьте учебный диалог<textarea value={transcript} onChange={(event) => setTranscript(event.target.value)} rows={5} placeholder={'00:00 Клиент: А после акции столько же?\n00:04 Оператор: Сейчас уточню условия…'}/></label>}
        <div className="modal-actions"><button type="button" className="button button-quiet" onClick={() => setUploadOpen(false)}>Отмена</button><button className="button button-primary" disabled={!audioFiles.length && !transcript.trim()}>{busy ? 'Добавляем…' : 'Добавить в очередь'}</button></div>
      </fieldset>
      <small className="upload-help" role="status">{busy ? 'Загружаем звонки. Дождитесь результата.' : 'После загрузки без ASR настройки запись останется в очереди, а транскрипт можно внести вручную.'}</small>
    </form></dialog>}
    <Toaster position="bottom-right" richColors/>
  </div>
>>>>>>> origin/dima_a1_blok1
=======
>>>>>>> origin/main
}
