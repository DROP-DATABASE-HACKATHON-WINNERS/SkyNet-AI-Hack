import { ArrowLeft, AudioLines, CircleAlert, FileText, Highlighter, MessageSquare, Sparkles, Trash2 } from 'lucide-react'
import { useImperativeHandle, useRef, useState } from 'react'
import type { ReactNode, Ref } from 'react'
import { Badge, Button, Card, EmptyState } from '../components/ui'
import { CallPlayer } from './CallPlayer'
import { callDate, timecode } from './call-data'
import type { AnalysisState, CallRecord, Utterance } from './call-data'
import type { AnnotationEdit, Review, TranscriptRange } from './review-api'
import { RouteLink } from '../routes'

function IssueSummary({ analysis, onJump }: { analysis: AnalysisState; onJump: (time: number) => void }) {
  return (
    <Card className="call-section" aria-labelledby="summary-title">
      <div className="section-title">
        <span className="section-icon"><Sparkles aria-hidden="true" className="size-5" /></span>
        <h2 id="summary-title">Резюме разговора</h2>
        {analysis.status === 'ready' && analysis.result.findings.length > 0 && (
          <Badge variant="error">Замечания: {analysis.result.findings.length}</Badge>
        )}
      </div>
      {analysis.status === 'ready' ? (
        <>
          <p className="text-sm leading-relaxed text-muted">{analysis.result.summary}</p>
          {analysis.result.findings.length > 0 ? (
            <ul className="findings">
              {analysis.result.findings.map(({ title, detail, at }) => (
                <li key={title}>
                  <button type="button" className="finding" onClick={() => onJump(at)} aria-label={`${title}. Прослушать с ${timecode(at)}`}>
                    <CircleAlert className="mt-0.5 size-4 shrink-0 text-error" aria-hidden="true" />
                    <span className="flex-1"><strong>{title}</strong><span className="finding-detail">{detail}</span></span>
                    <span className="time-chip">{timecode(at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="text-sm font-semibold text-success">Замечаний нет</p>}
        </>
      ) : (
        <p className="text-sm leading-relaxed text-muted" role="status">
          {analysis.status === 'processing' ? 'Запись обрабатывается…' : analysis.status === 'error' ? analysis.message : 'Автоматический анализ пока недоступен.'}
        </p>
      )}
    </Card>
  )
}

function groupTurns(transcript: Utterance[]) {
  const turns: (Utterance & { index: number })[][] = []
  for (const [index, phrase] of transcript.entries()) {
    const turn = turns.at(-1)
    const previous = turn?.at(-1)
    if (previous?.speaker === phrase.speaker && phrase.at - previous.end <= 2) turn?.push({ ...phrase, index })
    else turns.push([{ ...phrase, index }])
  }
  return turns
}

function selectionRanges(container: HTMLElement): TranscriptRange[] {
  const selection = window.getSelection()
  if (!selection?.rangeCount || selection.isCollapsed) return []
  const range = selection.getRangeAt(0)
  if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) return []
  return Array.from(container.querySelectorAll<HTMLElement>('[data-phrase]')).flatMap(element => {
    if (!range.intersectsNode(element)) return []
    const selected = document.createRange()
    selected.selectNodeContents(element)
    const start = selected.cloneRange()
    if (element.contains(range.startContainer)) start.setEnd(range.startContainer, range.startOffset)
    else start.collapse(true)
    if (element.contains(range.endContainer)) selected.setEnd(range.endContainer, range.endOffset)
    const startOffset = Array.from(start.toString()).length
    const text = selected.toString()
    const selectedText = Array.from(text).slice(startOffset).join('')
    return selectedText.trim() ? [{
      phrase: Number(element.dataset.phrase), start: startOffset, end: Array.from(text).length, text: selectedText,
    }] : []
  })
}

function markedPhrase(text: string, ranges: TranscriptRange[]) {
  const chars = Array.from(text)
  const valid = ranges.filter(({ start, end, text: quote }) => chars.slice(start, end).join('') === quote)
  const edges = [...new Set([0, chars.length, ...valid.flatMap(({ start, end }) => [start, end])])].sort((a, b) => a - b)
  return edges.slice(0, -1).map((start, index) => {
    const part = chars.slice(start, edges[index + 1]).join('')
    return valid.some(range => range.start <= start && start < range.end)
      ? <mark key={start} className="phrase-mark">{part}</mark> : part
  })
}

type AnnotationControls = { review: Review; busy: boolean; edit: (change: AnnotationEdit) => Promise<boolean> }

function Transcript({ analysis, published, operatorName, position, onJump, annotations, onChat }: {
  analysis: AnalysisState; published?: Utterance[] | null; operatorName?: string | null; position: number
  onJump: (time: number) => void; annotations?: AnnotationControls; onChat: () => void
}) {
  const [showEmotions, setShowEmotions] = useState(false)
  const [editing, setEditing] = useState(false)
  const [selected, setSelected] = useState<TranscriptRange[]>([])
  const [selectionWarning, setSelectionWarning] = useState(false)
  const prose = useRef<HTMLDivElement>(null)
  const transcript = analysis.status === 'ready' ? analysis.result.transcript : published ?? []
  const isEditing = Boolean(annotations && editing)
  const { marks = [], findings = [], dismissedFindings = [] } = annotations?.review ?? {}
  const highlights = marks.flatMap(mark => mark.ranges)
  const activeErrors = findings.filter(item => item.kind === 'error')

  function readSelection() {
    if (!isEditing || !prose.current) return
    const ranges = selectionRanges(prose.current)
    const overlaps = ranges.some(range => activeErrors.some(item => item.phrase === range.phrase)
      || highlights.some(item => item.phrase === range.phrase && item.start < range.end && range.start < item.end))
    setSelectionWarning(overlaps)
    setSelected(overlaps ? [] : ranges)
  }

  return (
    <Card className="call-section" aria-labelledby="transcript-title">
      <div className="transcript-head">
        <div className="section-title"><span className="section-icon"><FileText aria-hidden="true" className="size-5" /></span><h2 id="transcript-title">Транскрипция</h2></div>
        <div className="flex flex-wrap items-center gap-3">
          {transcript.some(({ emotion }) => Boolean(emotion)) && (
            <label className="emotion-toggle"><input type="checkbox" checked={showEmotions} onChange={(event) => setShowEmotions(event.currentTarget.checked)} /> Эмоции</label>
          )}
          {annotations && transcript.length > 0 && <Button variant="outline" size="sm" aria-pressed={isEditing}
            onClick={() => { setEditing(!editing); setSelected([]); setSelectionWarning(false) }}>
            <Highlighter className="size-4" aria-hidden="true" /> {isEditing ? 'Завершить разметку' : 'Редактировать разметку'}
          </Button>}
        </div>
      </div>
      {transcript.length > 0 ? (
        <>
          {published?.length ? <p className="text-sm text-muted">Автоматическая расшифровка. Наличие персональных данных зависит от обработки на сервере.</p> : null}
          {isEditing ? <div className="annotation-guide text-sm">
            <p><strong>Добавить ошибку.</strong> Выделите нейтральный текст мышью и нажмите «Отметить как ошибку» под репликой.</p>
            <p><strong>Убрать красную отметку.</strong> Нажмите «Снять ошибку» рядом с замечанием.</p>
            {selectionWarning && <p className="text-error" role="status">В выделении уже есть ошибка. Выделите только нейтральный текст.</p>}
            {(marks.length > 0 || dismissedFindings.length > 0) && <Button size="sm" variant="outline" onClick={onChat}>Обсудить разметку</Button>}
          </div> : <p className="text-sm text-muted">Нажмите на предложение, чтобы прослушать его с начала.</p>}
          {isEditing && annotations && dismissedFindings.length > 0 && <details className="annotation-saved">
            <summary>Снятые ошибки ({dismissedFindings.length})</summary>
            <ul className="grid gap-2 pt-2">
              {dismissedFindings.map(item => <li key={item.id}>
                <span>Снято · {timecode(item.at)} · {item.title}</span>
                <Button size="sm" variant="outline" disabled={annotations.busy} onClick={() => void annotations.edit({ action: 'restore_finding', id: item.id })}>Вернуть ошибку</Button>
              </li>)}
            </ul>
          </details>}
          <div className={`transcript-prose${isEditing ? ' transcript-editing' : ''}`} ref={prose} onPointerUp={readSelection} onKeyUp={readSelection}>
            {groupTurns(transcript).map((turn) => {
              const { at, speaker } = turn[0]
              const emotions = [...new Set(turn.flatMap(({ emotion }) => emotion ? [emotion] : []))]
              const issues = annotations ? [] : [...new Set(turn.flatMap(({ issue }) => issue ? [issue] : []))]
              const errors = activeErrors.filter(item => turn.some(phrase => phrase.index === item.phrase))
              const manualErrors = isEditing ? marks.filter(mark => mark.ranges.some(part =>
                turn.some(phrase => phrase.index === part.phrase))) : []
              const isSelectedTurn = isEditing && turn.some(phrase => phrase.index === selected.at(-1)?.phrase)
              return (
                <div className="transcript-turn" key={at}>
                  <div className="turn-byline">
                    <span className={speaker === 'Клиент' ? 'speaker speaker-client' : 'speaker'}>{speaker === 'Оператор' && operatorName ? `${operatorName} · оператор` : speaker}</span>
                    <span className="turn-time">{timecode(at)}</span>
                    {showEmotions && emotions.map((emotion) => <Badge key={emotion} variant={emotion === 'напряжённо' ? 'warning' : emotion === 'спокойно' ? 'success' : 'neutral'}>{emotion}</Badge>)}
                  </div>
                  <p className="turn-text">
                    {turn.map(({ index, at, end, text, issue }) => {
                      const problem = annotations ? errors.find(item => item.phrase === index)?.title : issue
                      const className = `transcript-phrase${problem ? ' phrase-issue' : ''}${position >= at && position < end ? ' phrase-active' : ''}`
                      const parts = markedPhrase(text, highlights.filter(part => part.phrase === index))
                      return <span key={index}>
                        {isEditing
                          ? <span className={className} data-phrase={index}>{parts}</span>
                          : <button type="button" className={className} onClick={() => onJump(at)}
                            title={`${timecode(at)}${problem ? ` · ${problem}` : ''}`}
                            aria-label={`${text} Прослушать с ${timecode(at)}`}>{parts}</button>}
                        {' '}
                      </span>
                    })}
                  </p>
                  {isSelectedTurn && annotations && <div className="annotation-selection">
                    <Button size="sm" disabled={annotations.busy} onPointerDown={event => event.preventDefault()} onClick={async () => {
                      if (await annotations.edit({ action: 'add_mark', ranges: selected })) {
                        setSelected([])
                        window.getSelection()?.removeAllRanges()
                      }
                    }}><Highlighter className="size-4" aria-hidden="true" /> Отметить как ошибку</Button>
                  </div>}
                  {issues.map((issue) => <p key={issue} className="issue-label"><CircleAlert className="size-4 shrink-0" aria-hidden="true" />{issue}</p>)}
                  {errors.map(item => <div className="issue-label items-center" key={item.id}>
                    <CircleAlert className="size-4 shrink-0" aria-hidden="true" />{item.title}
                    {isEditing && annotations && <Button size="sm" variant="outline" disabled={annotations.busy}
                      aria-label={`Снять ошибку: ${item.title}`}
                      onClick={() => void annotations.edit({ action: 'dismiss_finding', id: item.id })}>Снять ошибку</Button>}
                  </div>)}
                  {annotations && manualErrors.map(mark => <div className="issue-label items-center" key={mark.id}>
                    <CircleAlert className="size-4 shrink-0" aria-hidden="true" />Отмечено вручную
                    <Button size="sm" variant="outline" disabled={annotations.busy} onClick={() => void annotations.edit({ action: 'remove_mark', id: mark.id })}>
                      Снять ошибку
                    </Button>
                  </div>)}
                </div>
              )
            })}
          </div>
        </>
      ) : (
        <EmptyState icon={AudioLines} title={analysis.status === 'processing' ? 'Готовим расшифровку…' : 'Расшифровка пока недоступна'} description={analysis.status === 'error' ? analysis.message : undefined} />
      )}
    </Card>
  )
}

export type CallPlayback = { jump: (at: number) => void }

export function CallDetail({ call, onChat, onDelete, playback, managerPanel, annotations, showTranscript = true }: {
  call: CallRecord; onChat: () => void; onDelete?: () => void; playback?: Ref<CallPlayback>; managerPanel?: ReactNode; annotations?: AnnotationControls; showTranscript?: boolean
}) {
  const audio = useRef<HTMLAudioElement>(null)
  const [position, setPosition] = useState(0)
  const [error, setError] = useState('')

  function jump(seconds: number) {
    if (!Number.isFinite(seconds) || seconds < 0) return
    const element = audio.current
    if (!element) return
    element.currentTime = Number.isFinite(element.duration) ? Math.min(element.duration, seconds) : seconds
    setPosition(seconds)
    void element.play().catch(() => setError('Не удалось воспроизвести этот фрагмент.'))
  }

  useImperativeHandle(playback, () => ({ jump }))

  return (
    <article className="call-detail">
      <div className="call-heading">
        <div className="min-w-0 space-y-2">
          <RouteLink href="/calls" className="call-breadcrumb"><ArrowLeft className="size-4" aria-hidden="true" /> Журнал звонков</RouteLink>
          <h1>{call.title}</h1>
          <div className="call-meta">
            <time dateTime={call.date}>{callDate.format(new Date(call.date))}</time>
            {call.operatorName && <span>{call.operatorName}</span>}
            {call.demo ? <Badge variant="info">Демо-звонок</Badge> : <Badge variant="neutral">{call.converted ? 'WAV → MP3' : 'MP3'}</Badge>}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" className="chat-trigger" onClick={onChat} aria-haspopup="dialog" aria-label="Чат по звонку">
            <MessageSquare className="size-4 text-brand-ink" aria-hidden="true" /> Чат
          </Button>
          <Button variant="outline" onClick={onDelete} disabled={!onDelete} title={!onDelete ? 'Удаление не поддерживается локальным API' : undefined} aria-label="Удалить запись">
            <Trash2 className="size-4 text-error" aria-hidden="true" /> Удалить
          </Button>
        </div>
      </div>
      <CallPlayer call={call} audio={audio} position={position} onPosition={setPosition} error={error} onError={setError} />
      {managerPanel && (call.processingMessage || ['queued', 'transcribing', 'analyzing'].includes(call.processingStage ?? '')) &&
        <p className="text-sm text-muted" role="status">{call.processingMessage || (call.processingStage === 'queued'
          ? 'Звонок в очереди локального агента.' : call.processingStage === 'transcribing' ? 'Готовим расшифровку…' : 'Анализируем разговор…')}</p>}
      {managerPanel || <IssueSummary analysis={call.analysis} onJump={jump} />}
      {showTranscript && <Transcript analysis={call.analysis} published={call.transcript} operatorName={call.operatorName} position={position}
        onJump={jump} annotations={annotations} onChat={onChat} />}
    </article>
  )
}
