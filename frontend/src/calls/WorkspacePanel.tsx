import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Card, Drawer, Textarea } from '../components/ui'
import { timecode } from './call-data'
import { ApiError, getWorkspace, runWorkspaceCommand, stageLabels } from './workspace-api'
import type { ResultNotice, Stage, Workspace, WorkspaceCommand, WorkspaceResult } from './workspace-api'

const statusLabels: Record<string, string> = {
  pending: 'Ожидает выполнения', queued: 'В очереди', running: 'Выполняется', failed: 'Ошибка',
  completed: 'Завершено', succeeded: 'Завершено', awaiting_feedback: 'Ожидает комментария руководителя',
  awaiting_input: 'Нужно уточнение', pending_feedback: 'Ожидает комментария руководителя',
}
const decisionLabels = { accept: 'Подтверждено', edit: 'Исправлено', reject: 'Снято' }
const knownTime = (value: number | null): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
const segmentElementId = (id: string) => `workspace-segment-${encodeURIComponent(id)}`
const resultStatusLabels: Record<string, string> = {
  ready: 'Выполнено', succeeded: 'Выполнено', completed: 'Выполнено', partial: 'Частично · есть неполные проверки',
  pending: 'Ожидает выполнения', queued: 'В очереди', running: 'Выполняется', failed: 'Ошибка', error: 'Ошибка',
  unavailable: 'Недоступно', not_ready: 'Не готово', awaiting_block7: 'Ожидает Б7', skipped: 'Пропущено',
}
const feedbackReadinessLabels: Record<string, string> = {
  draft: 'Черновик · не отправлен', empty: 'Нет подтверждённых пунктов по данным сервера',
  not_ready: 'Не готова', awaiting_block7: 'Ожидает Б7',
}
function hasNotices(value: ResultNotice | undefined): boolean {
  if (value == null || value === false || value === '') return false
  if (Array.isArray(value)) return value.some(hasNotices)
  if (typeof value === 'object') return Object.values(value).some(hasNotices)
  return true
}

function ResultChecks({ result }: { result: WorkspaceResult }) {
  // Never infer completed checks from empty findings/diagnostics or absent
  // metadata on older artifacts. Show every baseline stage, including B2.
  const stages = [...new Set([...Object.keys(stageLabels), ...Object.keys(result.stageStatus ?? {})])]
  return <Card className="call-section" aria-labelledby="result-checks-title">
    <div className="section-title"><h2 id="result-checks-title">Полнота проверки</h2>
      <Badge variant="neutral">Статус результата: {result.status ? resultStatusLabels[result.status] ?? result.status : 'не сообщён'}</Badge>
    </div>
    <p className="text-sm">{result.reviewComplete === true
      ? 'Сервер отметил ревью завершённым. Это не отменяет предупреждения и ограничения отдельных этапов.'
      : result.reviewComplete === false ? 'Ревью не завершено.' : 'Завершённость ревью не сообщена сервером.'}</p>
    <ul className="grid gap-2 text-sm" aria-label="Полнота этапов">{stages.map(stage => {
      const status = result.stageStatus?.[stage]
      const completed = status != null && ['ready', 'succeeded', 'completed'].includes(status)
      return <li key={stage} className="flex flex-wrap gap-2 items-center">
        <strong>{stageLabels[stage as Stage] ?? stage}</strong>
        <Badge variant={completed ? 'neutral' : 'warning'}>{status ? resultStatusLabels[status] ?? status : 'Статус не сообщён · выполнение не подтверждено'}</Badge>
      </li>
    })}</ul>
    {(['warnings', 'limitations'] as const).map(key => <div className="grid gap-2 text-sm" key={key}>
      <h3 className="font-semibold">{key === 'warnings' ? 'Предупреждения' : 'Ограничения'}</h3>
      {hasNotices(result[key]) ? <pre className="whitespace-pre-wrap break-words text-warning">{typeof result[key] === 'string' ? result[key] : JSON.stringify(result[key], null, 2)}</pre>
        : <p className="text-muted">{result[key] == null ? 'Не переданы сервером.' : 'Сервер не перечислил отдельных сообщений.'} Отсутствие сообщений не подтверждает полноту проверки.</p>}
    </div>)}
    <p className="text-sm text-muted">Пустой список замечаний не означает, что проверка пройдена или ошибок нет. Учитывайте статусы всех этапов, особенно Б2 · Эмоции, предупреждения и ограничения.</p>
  </Card>
}

function FindingCard({ finding, result, decision, disabled, onDecide, onEvidence }: {
  finding: WorkspaceResult['findings'][number]; result: WorkspaceResult
  decision?: Workspace['decisions'][number]; disabled: boolean
  onDecide: (decision: 'accept' | 'edit' | 'reject', text?: string) => void
  onEvidence: (ids: string[]) => void
}) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState(decision?.decision === 'edit' && decision.text ? decision.text : finding.recommendation)
  const cited = result.segments.filter(segment => finding.segmentIds.includes(segment.id))
  return <li className="rounded-xl border border-line p-4 space-y-3">
    <p className="font-semibold whitespace-pre-wrap">{finding.text}</p>
    <p className="text-sm whitespace-pre-wrap">{finding.recommendation}</p>
    <div className="flex flex-wrap gap-2 items-center">
      <Button size="sm" variant="outline" disabled={!cited.length} onClick={() => onEvidence(finding.segmentIds)}>Показать основания ({cited.length})</Button>
      {decision && <Badge variant={decision.decision === 'reject' ? 'neutral' : 'success'}>{decisionLabels[decision.decision]}</Badge>}
    </div>
    {!cited.length && <p className="text-sm text-muted">Ссылки на исходные реплики недоступны. Доказательство не подставлено автоматически.</p>}
    {decision?.text && <p className="text-sm whitespace-pre-wrap">{decision.decision === 'edit' ? 'Исправленная рекомендация руководителя' : 'Решение руководителя'}: {decision.text}</p>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" disabled={disabled} onClick={() => onDecide('accept')}>Подтвердить</Button>
      <Button size="sm" variant="outline" disabled={disabled} aria-expanded={editing} onClick={() => setEditing(!editing)}>Исправить рекомендацию</Button>
      <Button size="sm" variant="outline" disabled={disabled} onClick={() => onDecide('reject')}>Снять</Button>
    </div>
    {editing && <div className="grid gap-2">
      <label className="grid gap-2 text-sm font-semibold">Исправленная рекомендация<Textarea value={text} maxLength={4000} onChange={event => setText(event.target.value)} /></label>
      <Button size="sm" disabled={disabled || !text.trim()} onClick={() => onDecide('edit', text.trim())}>Сохранить рекомендацию на сервере</Button>
    </div>}
  </li>
}

export function WorkspacePanel({ callId, chatOpen, onCloseChat, onJump }: {
  callId: string; chatOpen: boolean; onCloseChat: () => void; onJump: (seconds: number) => void
}) {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [lastResult, setLastResult] = useState<WorkspaceResult | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState<WorkspaceCommand | null>(null)
  const [stale, setStale] = useState(false)
  const [focused, setFocused] = useState<string[]>([])
  const locked = useRef(false)
  const alive = useRef(true)
  const current = useRef<Workspace | null>(null)
  const log = useRef<HTMLOListElement>(null)

  function apply(next: Workspace) {
    if (!alive.current || (current.current && next.revision < current.current.revision)) return
    current.current = next
    setWorkspace(next)
    if (next.result) setLastResult(previous => !previous || next.result!.version >= previous.version ? next.result : previous)
  }

  async function refresh(signal?: AbortSignal) {
    const next = await getWorkspace(callId, signal)
    if (signal?.aborted || !alive.current) return
    apply(next)
    setStale(false)
  }

  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try { await refresh(controller.signal) }
      catch (problem) {
        if (!controller.signal.aborted && alive.current) {
          setError(problem instanceof Error ? problem.message : 'Не удалось загрузить рабочее пространство.')
          if (problem instanceof ApiError && problem.status === 401) {
            current.current = null; setWorkspace(null); setLastResult(null)
          }
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void poll(), 4000)
    }
    void poll()
    return () => { alive.current = false; controller.abort(); clearTimeout(timer) }
  }, [callId])

  useEffect(() => { if (chatOpen && log.current) log.current.scrollTop = log.current.scrollHeight }, [chatOpen, workspace?.messages.length])

  async function submit(command: WorkspaceCommand) {
    if (locked.current) return
    locked.current = true; setBusy(true); setError('')
    try {
      const next = await runWorkspaceCommand(callId, command)
      if (!alive.current) return
      apply(next); setRetry(null); setStale(false)
      if (command.kind === 'chat') setText(value => value.trim() === command.body.text ? '' : value)
    } catch (problem) {
      if (!alive.current) return
      if (problem instanceof ApiError && problem.status === 409) {
        setRetry(null); setStale(true)
        setError('Ревизия изменилась. Обновляем данные; ваш текст сохранён. Проверьте актуальный результат и повторите действие осознанно.')
        try { await refresh() }
        catch { setError('Конфликт ревизий. Обновление не удалось; текст сохранён. Нажмите «Обновить».') }
      } else {
        // A lost response may already have committed. Keep the exact request for
        // explicit idempotent retry; do not turn an error into an assistant reply.
        setRetry(!(problem instanceof ApiError) || problem.status >= 500 ? command : null)
        setError(problem instanceof Error ? problem.message : 'Не удалось сохранить действие.')
        if (problem instanceof ApiError && problem.status === 401) {
          current.current = null; setWorkspace(null); setLastResult(null)
        }
      }
    } finally {
      locked.current = false
      if (alive.current) setBusy(false)
    }
  }

  const disabled = busy || !workspace || stale || Boolean(retry)
  const result = workspace ? workspace.result ?? lastResult : null
  const active = workspace?.actions.some(action => action.kind === 'rerun' && ['pending', 'queued', 'running'].includes(action.status))
  function send(stage?: Stage) {
    if (disabled || !current.current) return
    const message = text.trim() || (stage ? `Выполни этап: ${stageLabels[stage]}.` : '')
    if (!message) return
    void submit({ kind: 'chat', body: { requestId: crypto.randomUUID(), expectedRevision: current.current.revision, text: message, ...(stage ? { stage } : {}) } })
  }
  function evidence(ids: string[]) {
    setFocused(ids)
    const segments = result?.segments.filter(segment => ids.includes(segment.id)) ?? []
    const first = segments[0]
    if (first) {
      const element = document.getElementById(segmentElementId(first.id))
      element?.focus({ preventScroll: true }); element?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
    const timed = segments.find(segment => knownTime(segment.startMs))
    if (timed && knownTime(timed.startMs)) onJump(timed.startMs / 1000)
  }
  const errorBox = error && <p role="alert" className="text-sm text-error whitespace-pre-wrap">{error}</p>
  const retryBox = retry && <div className="grid gap-2">
    <p className="text-sm text-muted">Ответ не получен. Новые действия заблокированы, чтобы не создать дубликат. Повтор использует тот же requestId, ревизию и тело.</p>
    <Button size="sm" variant="outline" disabled={busy} onClick={() => void submit(retry)}>Повторить тот же запрос</Button>
  </div>

  return <>
    <Card className="call-section">
      <div className="section-title"><h2>Рабочее пространство руководителя</h2>{workspace && <Badge>Ревизия {workspace.revision}</Badge>}</div>
      <p className="text-sm text-muted">Чат, решения и результаты сохраняются на сервере. Комментарии относятся к этому звонку, а не к публикации общей политики.</p>
      {errorBox}{retryBox}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={busy} onClick={() => { void refresh().then(() => setError('')).catch(problem => setError(problem.message)) }}>Обновить</Button>
        {(Object.keys(stageLabels) as Stage[]).map(stage => <Button size="sm" variant="outline" key={stage} disabled={disabled || active} onClick={() => send(stage)}>{stageLabels[stage]}</Button>)}
      </div>
      <p className="text-sm text-muted">Кнопки этапов учитывают текст в чате как уточнение. Для ответа на запрос обратной связи напишите комментарий в чат.</p>
      <ul className="grid gap-2" aria-label="Серверные действия" aria-live="polite">{workspace?.actions.map(action => <li key={action.id} className="text-sm">
        <strong>{stageLabels[action.stage as Stage] ?? (action.stage === 'policy' ? 'Локальное предложение по правилам' : action.stage || action.kind)}</strong> · {action.kind === 'policy_proposal' && action.status === 'pending' ? 'Ожидает рассмотрения · не опубликовано' : statusLabels[action.status] ?? action.status}
        <span className="text-muted"> · {action.kind}</span>
        {action.error && <p className="text-error whitespace-pre-wrap">{action.error}</p>}
      </li>)}</ul>
      {active && result && <p role="status" className="text-sm text-muted">Идёт новый запуск. Показан предыдущий сохранённый результат, версия {result.version}; полнота его проверки указана ниже.</p>}
      {!workspace && !error && <p role="status">Загружаем серверное рабочее пространство…</p>}
      {workspace && !result && <p role="status">Сохранённого результата пока нет. Запустите транскрипцию или уточните задачу в чате.</p>}
    </Card>
    {result && <>
      <ResultChecks result={result} />
      <Card className="call-section">
        <div className="section-title"><h2>Б6 · Краткий конспект</h2><Badge>Версия результата {result.version}</Badge></div>
        <p className="text-sm whitespace-pre-wrap">{result.summary || 'Конспект ещё не готов.'}</p>
        <h3 className="font-semibold">Сохранённая обратная связь по решениям руководителя (не Б7)</h3>
        <p className="text-sm text-muted">Человеческие решения и исправления сохраняются на сервере; комментарии — в истории чата. Этот текст не является учебным диалогом Б7 или подтверждением отправки сотруднику.</p>
        <p className="text-sm">Готовность подготовки: {feedbackReadinessLabels[result.feedbackReadiness ?? result.feedbackStatus ?? ''] ?? result.feedbackReadiness ?? result.feedbackStatus ?? 'не сообщена сервером'}</p>
        <p className="text-sm whitespace-pre-wrap">{result.feedback || 'Сохранённого текста обратной связи нет. Это не подтверждает завершение проверки.'}</p>
      </Card>
      <Card className="call-section">
        <div className="section-title"><h2>Замечания и решения</h2><Badge>{result.findings.length}</Badge></div>
        <ul className="grid gap-3">{result.findings.map(finding => <FindingCard key={`${result.version}:${finding.id}`} finding={finding} result={result}
          decision={workspace?.decisions.filter(item => item.resultVersion === result.version && item.findingId === finding.id).at(-1)}
          disabled={disabled || active || result.version !== workspace?.result?.version}
          onEvidence={evidence} onDecide={(decision, editedText) => {
            if (!current.current) return
            void submit({ kind: 'decision', body: { requestId: crypto.randomUUID(), expectedRevision: current.current.revision, findingId: finding.id, decision, ...(editedText ? { text: editedText } : {}) } })
          }} />)}</ul>
        {!result.findings.length && <p className="text-sm text-muted">В доступном результате нет замечаний. Это не подтверждает отсутствие ошибок или завершение проверки: учитывайте полноту этапов и ограничения выше.</p>}
      </Card>
      <Card className="call-section" aria-labelledby="workspace-transcript-title">
        <div className="section-title"><h2 id="workspace-transcript-title">Исходные реплики</h2></div>
        <p className="text-sm text-muted">Основания выделяются целыми репликами: сервер не передаёт диапазоны слов. Неизвестные роли и время не восстанавливаются догадкой.</p>
        <div className="transcript-prose">{result.segments.map(segment => <div id={segmentElementId(segment.id)} tabIndex={-1} key={segment.id}
          className={`transcript-turn workspace-evidence${focused.includes(segment.id) ? ' evidence-focused' : ''}`}>
          <div className="turn-byline"><span className="speaker">{segment.speaker === 'operator' ? 'Оператор' : segment.speaker === 'customer' ? 'Клиент' : segment.speaker === 'unknown' || !segment.speaker ? 'Роль не определена' : segment.speaker}</span>
            {knownTime(segment.startMs) ? <button className="time-chip" onClick={() => { if (knownTime(segment.startMs)) onJump(segment.startMs / 1000) }}>{timecode(segment.startMs / 1000)}</button> : <span className="text-xs text-muted">Время не определено</span>}
          </div><p className="turn-text whitespace-pre-wrap">{segment.text}</p>
        </div>)}</div>
      </Card>
    </>}
    <Card className="call-section"><h2 className="font-bold">Б7 · Обратная связь сотруднику — скоро</h2><p className="text-sm text-muted">Учебный диалог и внешняя доставка не подключены. Комментарий руководителя и конспект Б6 не являются Б7. Письма не отправляются.</p></Card>
    <Drawer open={chatOpen} onClose={onCloseChat} title="Чат по звонку · серверная история">
      <div className="chat-layout">
        <p className="text-sm text-muted">Задайте вопрос, уточните предыдущую задачу или ответьте на ожидающий комментарий. История восстановится после перезагрузки.</p>
        <ol className="chat-log" ref={log} aria-label="Сохранённые сообщения" aria-live="polite">{workspace?.messages.map(message => <li key={message.id} className={`chat-bubble ${message.role === 'user' ? 'chat-user' : ''}`}>
          <strong className="text-xs">{message.role === 'user' ? 'Руководитель' : message.role === 'assistant' ? 'Помощник' : message.role === 'system' ? 'Система' : message.role}
            {message.operatorName ? ` · ${message.operatorName}` : ''}</strong><p className="whitespace-pre-wrap break-words">{message.text}</p>
        </li>)}</ol>
        {errorBox}{retryBox}
        <form className="chat-form" onSubmit={event => { event.preventDefault(); send() }}>
          <label className="grid gap-2 text-sm font-semibold">Сообщение / уточнение / обратная связь
            <Textarea rows={3} maxLength={4000} value={text} onChange={event => setText(event.target.value)} />
          </label>
          <div className="flex flex-wrap gap-2"><Button type="submit" loading={busy} disabled={disabled || !text.trim()}>Отправить в рабочее пространство</Button>
            <Button variant="outline" disabled={disabled || active} onClick={() => send('feedback')}>Сформировать обратную связь по решениям</Button></div>
        </form>
      </div>
    </Drawer>
  </>
}
