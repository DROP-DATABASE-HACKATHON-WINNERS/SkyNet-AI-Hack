import { ArrowLeft, AudioLines, CircleAlert, FileText, MessageSquare, Sparkles } from 'lucide-react'
import { useImperativeHandle, useRef, useState } from 'react'
import type { ReactNode, Ref } from 'react'
import { Badge, Button, Card, EmptyState } from '../components/ui'
import { CallPlayer } from './CallPlayer'
import { callDate, timecode } from './call-data'
import type { AnalysisState, CallRecord, Utterance } from './call-data'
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
          {analysis.status === 'processing' ? 'Анализируем запись…' : analysis.status === 'error' ? analysis.message : 'Автоматический анализ появится после подключения AI-пайплайна. Запись уже можно прослушать.'}
        </p>
      )}
    </Card>
  )
}

function groupTurns(transcript: Utterance[]) {
  const turns: Utterance[][] = []
  for (const phrase of transcript) {
    const turn = turns.at(-1)
    const previous = turn?.at(-1)
    if (previous?.speaker === phrase.speaker && phrase.at - previous.end <= 2) turn?.push(phrase)
    else turns.push([phrase])
  }
  return turns
}

function Transcript({ analysis, published, operatorName, position, onJump }: { analysis: AnalysisState; published?: Utterance[] | null; operatorName?: string | null; position: number; onJump: (time: number) => void }) {
  const [showEmotions, setShowEmotions] = useState(false)
  const transcript = analysis.status === 'ready' ? analysis.result.transcript : published ?? []

  return (
    <Card className="call-section" aria-labelledby="transcript-title">
      <div className="transcript-head">
        <div className="section-title"><span className="section-icon"><FileText aria-hidden="true" className="size-5" /></span><h2 id="transcript-title">Транскрипция</h2></div>
        {transcript.some(({ emotion }) => Boolean(emotion)) && (
          <label className="emotion-toggle"><input type="checkbox" checked={showEmotions} onChange={(event) => setShowEmotions(event.currentTarget.checked)} /> Эмоции</label>
        )}
      </div>
      {transcript.length > 0 ? (
        <>
          {published?.length ? <p className="text-sm text-muted">Автоматическая расшифровка. Персональные данные в тексте скрыты.</p> : null}
          <p className="text-sm text-muted">Нажмите на предложение, чтобы прослушать его с начала.</p>
          <div className="transcript-prose">
            {groupTurns(transcript).map((turn) => {
              const { at, speaker } = turn[0]
              const emotions = [...new Set(turn.flatMap(({ emotion }) => emotion ? [emotion] : []))]
              const issues = [...new Set(turn.flatMap(({ issue }) => issue ? [issue] : []))]
              return (
                <div className="transcript-turn" key={at}>
                  <div className="turn-byline">
                    <span className={speaker === 'Клиент' ? 'speaker speaker-client' : 'speaker'}>{speaker === 'Оператор' && operatorName ? `${operatorName} · оператор` : speaker}</span>
                    <span className="turn-time">{timecode(at)}</span>
                    {showEmotions && emotions.map((emotion) => <Badge key={emotion} variant={emotion === 'напряжённо' ? 'warning' : emotion === 'спокойно' ? 'success' : 'neutral'}>{emotion}</Badge>)}
                  </div>
                  <p className="turn-text">
                    {turn.map(({ at, end, text, issue }) => (
                      <span key={at}>
                        <button type="button" className={`transcript-phrase${issue ? ' phrase-issue' : ''}${position >= at && position < end ? ' phrase-active' : ''}`}
                          onClick={() => onJump(at)} title={`${timecode(at)}${issue ? ` · ${issue}` : ''}`} aria-label={`${text} Прослушать с ${timecode(at)}`}>{text}</button>{' '}
                      </span>
                    ))}
                  </p>
                  {issues.map((issue) => <p key={issue} className="issue-label"><CircleAlert className="size-4 shrink-0" aria-hidden="true" />{issue}</p>)}
                </div>
              )
            })}
          </div>
        </>
      ) : (
        <EmptyState icon={AudioLines} title={analysis.status === 'processing' ? 'Готовим расшифровку…' : 'Расшифровка пока недоступна'} description="Реплики оператора и клиента появятся после подключения сервиса транскрипции." />
      )}
    </Card>
  )
}

export type CallPlayback = { jump: (at: number) => void }

export function CallDetail({ call, onChat, playback, managerPanel }: {
  call: CallRecord; onChat: () => void; playback?: Ref<CallPlayback>; managerPanel?: ReactNode
}) {
  const audio = useRef<HTMLAudioElement>(null)
  const [position, setPosition] = useState(0)
  const [error, setError] = useState('')

  function jump(seconds: number) {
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
        <Button variant="outline" className="chat-trigger" onClick={onChat} aria-haspopup="dialog" aria-label="Чат по звонку">
          <MessageSquare className="size-4 text-brand-ink" aria-hidden="true" /> Чат
        </Button>
      </div>
      <CallPlayer call={call} audio={audio} position={position} onPosition={setPosition} error={error} onError={setError} />
      {managerPanel || <IssueSummary analysis={call.analysis} onJump={jump} />}
      <Transcript analysis={call.analysis} published={call.transcript} operatorName={call.operatorName} position={position} onJump={jump} />
    </article>
  )
}
