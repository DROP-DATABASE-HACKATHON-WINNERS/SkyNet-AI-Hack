import { ArrowLeft, AudioLines, ChevronRight, CircleAlert, FileText, MessageSquare, Sparkles } from 'lucide-react'
import { useRef, useState } from 'react'
import { Badge, Button, Card, EmptyState } from '../components/ui'
import { CallPlayer } from './CallPlayer'
import { callDate, timecode } from './call-data'
import type { AnalysisState, CallRecord, Utterance } from './call-data'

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

function TimedWords({ words, onJump }: { words: NonNullable<Utterance['words']>; onJump: (time: number) => void }) {
  const [index, setIndex] = useState(0)

  return (
    <span className="timed-words" role="group" aria-label="Слова с таймкодами. Для перехода между словами используйте стрелки">
      {words.map((word, offset) => (
        <button key={offset} type="button" tabIndex={index === offset ? 0 : -1} title={timecode(word.at)}
          onFocus={() => setIndex(offset)} onClick={() => onJump(word.at)}
          onKeyDown={(event) => {
            const step = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0
            if (!step) return
            event.preventDefault()
            const next = Math.max(0, Math.min(words.length - 1, offset + step))
            event.currentTarget.parentElement?.querySelectorAll('button')[next]?.focus()
          }}
        >{word.text}</button>
      ))}
    </span>
  )
}

function Transcript({ analysis, position, onJump }: { analysis: AnalysisState; position: number; onJump: (time: number) => void }) {
  const [showEmotions, setShowEmotions] = useState(false)
  const transcript = analysis.status === 'ready' ? analysis.result.transcript : []

  return (
    <Card className="call-section" aria-labelledby="transcript-title">
      <div className="transcript-head">
        <div className="section-title"><span className="section-icon"><FileText aria-hidden="true" className="size-5" /></span><h2 id="transcript-title">Транскрипция</h2></div>
        {transcript.length > 0 && (
          <label className="emotion-toggle"><input type="checkbox" checked={showEmotions} onChange={(event) => setShowEmotions(event.currentTarget.checked)} /> Эмоции</label>
        )}
      </div>
      {transcript.length > 0 ? (
        <>
          <p className="text-sm text-muted">Нажмите на таймкод реплики или на отдельное слово, чтобы прослушать этот момент.</p>
          <ol className="transcript-list">
            {transcript.map(({ at, end, text, speaker, emotion, issue, words }) => (
              <li key={at} className={`utterance ${issue ? 'utterance-issue' : ''} ${position >= at && position < end ? 'utterance-active' : ''}`}>
                <button type="button" className="time-chip" onClick={() => onJump(at)} aria-label={`Прослушать с ${timecode(at)}`}>{timecode(at)}</button>
                <div className="min-w-0 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <span className={`speaker ${speaker === 'Клиент' ? 'speaker-client' : ''}`}>{speaker}</span>
                    {showEmotions && <Badge variant={emotion === 'напряжённо' ? 'warning' : emotion === 'спокойно' ? 'success' : 'neutral'}>{emotion}</Badge>}
                  </div>
                  {words?.length ? <TimedWords words={words} onJump={onJump} /> : <button type="button" className="utterance-text" onClick={() => onJump(at)}>{text}</button>}
                  {issue && <p className="issue-label"><CircleAlert className="size-4 shrink-0" aria-hidden="true" />{issue}</p>}
                </div>
              </li>
            ))}
          </ol>
        </>
      ) : (
        <EmptyState icon={AudioLines} title={analysis.status === 'processing' ? 'Готовим расшифровку…' : 'Расшифровка пока недоступна'} description="Реплики оператора и клиента появятся после подключения сервиса транскрипции." />
      )}
    </Card>
  )
}

export function CallDetail({ call, onChat }: { call: CallRecord; onChat: () => void }) {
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

  return (
    <article className="call-detail">
      <div className="call-heading">
        <div className="min-w-0 space-y-2">
          <a href="#calls" className="call-breadcrumb"><ArrowLeft className="size-4 lg:hidden" aria-hidden="true" /> Журнал звонков <ChevronRight className="hidden size-3.5 lg:block" aria-hidden="true" /></a>
          <h1>{call.title}</h1>
          <div className="call-meta">
            <time dateTime={call.date}>{callDate.format(new Date(call.date))}</time>
            {call.demo ? <Badge variant="info">Демо-звонок</Badge> : <Badge variant="neutral">{call.converted ? 'WAV → MP3' : 'MP3'}</Badge>}
          </div>
        </div>
        <Button variant="outline" className="chat-trigger" onClick={onChat} aria-haspopup="dialog" aria-label="Чат по звонку">
          <MessageSquare className="size-4 text-brand-ink" aria-hidden="true" /> Чат
        </Button>
      </div>
      <CallPlayer call={call} audio={audio} position={position} onPosition={setPosition} error={error} onError={setError} />
      <IssueSummary analysis={call.analysis} onJump={jump} />
      <Transcript analysis={call.analysis} position={position} onJump={jump} />
    </article>
  )
}
