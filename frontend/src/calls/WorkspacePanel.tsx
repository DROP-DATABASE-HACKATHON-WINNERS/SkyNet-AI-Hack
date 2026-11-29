import { useEffect, useRef, useState } from 'react'
import { Badge, Button, Card, Drawer, Textarea } from '../components/ui'
import { ApiError, categoryLabels, findingCategory, findingSegments, getWorkspace, runWorkspaceCommand, stageLabels, workspaceProcessing } from './workspace-api'
import type { FindingCategory, ResultNotice, Stage, Workspace, WorkspaceCommand, WorkspaceResult } from './workspace-api'
import { FeedbackDrawer } from './FeedbackDrawer'
import { decisionLabels, knownTime, segmentElementId, WorkspaceTranscript } from './WorkspaceTranscript'

const statusLabels: Record<string, string> = {
  pending: 'Ожидает выполнения', queued: 'В очереди', running: 'Выполняется', failed: 'Ошибка',
  completed: 'Завершено', succeeded: 'Завершено', awaiting_feedback: 'Ожидает комментария руководителя',
  awaiting_input: 'Нужно уточнение', pending_feedback: 'Ожидает комментария руководителя',
}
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
  const cited = findingSegments(result, finding)
  return <li className="rounded-xl border border-line p-4 space-y-3">
    <Badge variant="neutral">{categoryLabels[findingCategory(finding)]}{!finding.category ? ' · категория не передана' : !Object.keys(categoryLabels).includes(finding.category) ? ` · категория сервера: ${finding.category}` : ''}</Badge>
    <h4 className="text-sm font-semibold">Замечание</h4>
    <p className="font-semibold whitespace-pre-wrap">{finding.text}</p>
    <h4 className="text-sm font-semibold">Рекомендация</h4>
    <p className="text-sm whitespace-pre-wrap">{finding.recommendation || 'Рекомендация не передана сервером.'}</p>
    <div className="flex flex-wrap gap-2 items-center">
      <Button size="sm" variant="outline" disabled={!cited.length} onClick={() => onEvidence(cited.map(segment => segment.id))}>Перейти к основаниям ({cited.length})</Button>
      <Badge variant={!decision || decision.decision === 'reject' ? 'neutral' : 'success'}>{decision ? decisionLabels[decision.decision] : 'Не рассмотрено'}</Badge>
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

function OperatorDraft({ result }: { result: WorkspaceResult | null }) {
  const [copyStatus, setCopyStatus] = useState('')
  const draft = result?.operatorDraft ?? ''
  return <Card className="call-section" aria-labelledby="operator-draft-title">
    <div className="section-title"><h2 id="operator-draft-title">4. Черновик для оператора</h2><Badge variant="warning">Черновик · не отправлен</Badge></div>
    <p className="text-sm text-muted">Предварительный текст из результата анализа для проверки руководителем. Он не равен обратной связи только по подтверждённым решениям и не является финальным Б7. Автоматической отправки, почты и доставки сотруднику здесь нет.</p>
    <label className="grid gap-2 text-sm font-semibold">Текст черновика
      <Textarea rows={8} readOnly value={draft} placeholder="Сервер пока не передал черновик для оператора." />
    </label>
    {!draft.trim() && <p className="text-sm text-muted">Черновик пока отсутствует. Конспект и сохранённая обратная связь не подставляются вместо него.</p>}
    <div><Button size="sm" variant="outline" disabled={!draft.trim()} onClick={async () => {
      try { await navigator.clipboard.writeText(draft); setCopyStatus('Черновик скопирован. Ничего не отправлено.') }
      catch { setCopyStatus('Не удалось скопировать автоматически. Выделите и скопируйте текст из поля вручную.') }
    }}>Скопировать черновик</Button></div>
    {copyStatus && <p role="status" className="text-sm">{copyStatus}</p>}
    <section className="grid gap-2 border-t border-line pt-4">
      <h3 className="font-semibold">Сохранённая обратная связь по подтверждённым решениям</h3>
      <p className="text-sm text-muted">Отдельный текст: только принятые и исправленные пункты текущей версии, без отклонённых и нерассмотренных замечаний. Это не черновик выше и не подтверждение отправки.</p>
      <p className="text-sm whitespace-pre-wrap">{result?.feedback || 'Сохранённого текста обратной связи нет. Это не подтверждает завершение проверки.'}</p>
      <h3 className="font-semibold">Финальный Б7 · отдельная готовность</h3>
      <p className="text-sm">Статус подготовки Б7: {feedbackReadinessLabels[result?.feedbackReadiness ?? result?.feedbackStatus ?? ''] ?? result?.feedbackReadiness ?? result?.feedbackStatus ?? 'не сообщён сервером'}</p>
      <p className="text-sm text-muted">Наличие черновика, конспекта или человеческой обратной связи не подтверждает готовность финального отчёта Б7. Учитывайте серверный статус и полноту ревью; доставка не выполняется.</p>
    </section>
  </Card>
}

export function WorkspacePanel({ callId, autoStart = false, chatOpen, onCloseChat, onJump }: {
  callId: string; autoStart?: boolean; chatOpen: boolean; onCloseChat: () => void; onJump: (seconds: number) => void
}) {
  const [workspace, setWorkspace] = useState<Workspace | null>(null)
  const [lastResult, setLastResult] = useState<WorkspaceResult | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState('')
  const [retry, setRetry] = useState<WorkspaceCommand | null>(null)
  const [stale, setStale] = useState(false)
  const [focused, setFocused] = useState<string[]>([])
  const [feedbackOpen, setFeedbackOpen] = useState(false)
  const locked = useRef(false)
  const alive = useRef(true)
  const current = useRef<Workspace | null>(null)
  const log = useRef<HTMLOListElement>(null)
  const initialRequested = useRef(false)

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
    setLoadError('')
    setStale(false)
    return next
  }

  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function poll() {
      try {
        const next = await refresh(controller.signal)
        // New uploads need no operator attribution to enter processing. Prefer
        // the server's initial action; only bridge older upload implementations
        // when the workspace proves that no run/result exists yet.
        if (autoStart && next && !initialRequested.current && !next.result && !next.actions.some(action => action.kind === 'rerun')) {
          initialRequested.current = true
          await submit({ kind: 'chat', body: { requestId: crypto.randomUUID(), expectedRevision: next.revision,
            text: 'Обработай новую запись: транскрипция и последующие этапы.', stage: 'asr' } })
        }
      }
      catch (problem) {
        if (!controller.signal.aborted && alive.current) {
          setLoadError(problem instanceof Error ? problem.message : 'Не удалось загрузить рабочее пространство.')
          if (problem instanceof ApiError && problem.status === 401) {
            current.current = null; setWorkspace(null); setLastResult(null)
          }
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void poll(), 4000)
    }
    void poll()
    return () => { alive.current = false; controller.abort(); clearTimeout(timer) }
  }, [callId, autoStart])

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

  const disabled = busy || !workspace || stale || Boolean(retry) || Boolean(loadError)
  const result = workspace ? workspace.result ?? lastResult : null
  const active = workspace ? workspaceProcessing(workspace) : false
  const latestRun = workspace?.actions.filter(action => action.kind === 'rerun').at(-1)
  const running = workspace?.actions.some(action => action.kind === 'rerun' && action.status === 'running')
  const failed = latestRun?.status === 'failed' || latestRun?.status === 'error'
  const decisionsDisabled = disabled || Boolean(active) || !result || result.version !== workspace?.result?.version
  function decide(findingId: string, decision: 'accept' | 'edit' | 'reject', text?: string) {
    if (decisionsDisabled || !current.current) return
    void submit({ kind: 'decision', body: { requestId: crypto.randomUUID(), expectedRevision: current.current.revision, findingId, decision, ...(text ? { text } : {}) } })
  }
  function send(stage?: Stage) {
    if (disabled || !current.current || workspaceProcessing(current.current)) return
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
  const errorBox = <>{loadError && <p role="alert" className="text-sm text-error whitespace-pre-wrap">{loadError} Автоматический опрос повторится; последние загруженные данные могут быть неактуальны.</p>}{error && <p role="alert" className="text-sm text-error whitespace-pre-wrap">{error}</p>}</>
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
        <Button size="sm" variant="outline" disabled={!result} onClick={() => setFeedbackOpen(true)}>Обратная связь · сравнить и исправить</Button>
        {(Object.keys(stageLabels) as Stage[]).map(stage => <Button size="sm" variant="outline" key={stage} disabled={disabled || active} onClick={() => send(stage)}>{stageLabels[stage]}</Button>)}
      </div>
      <p className="text-sm text-muted">Кнопки этапов учитывают текст в чате как уточнение. Для ответа на запрос обратной связи напишите комментарий в чат.</p>
      <p role="status" aria-live="polite" className={`text-sm ${failed && !active ? 'text-error' : 'text-muted'}`}>
        {active ? running ? 'Обработка выполняется. Состояние обновляется автоматически каждые 4 секунды.' : 'Запись в очереди. Ожидаем worker; состояние обновляется автоматически каждые 4 секунды.'
          : failed ? 'Последняя обработка завершилась ошибкой. Автоматический повтор модели не запускается.'
          : latestRun && ['succeeded', 'completed'].includes(latestRun.status) ? 'Последний запуск завершён по данным сервера. Полнота отдельных этапов указана ниже.'
          : workspace ? 'Активная задача обработки сервером не сообщена.' : 'Проверяем состояние обработки…'}
      </p>
      {active && <p className="text-sm text-muted">Повторный запуск и отправка новых команд временно отключены, чтобы не создавать дубликаты.</p>}
      <ul className="grid gap-2" aria-label="Серверные действия" aria-live="polite">{workspace?.actions.map(action => <li key={action.id} className="text-sm">
        <strong>{stageLabels[action.stage as Stage] ?? (action.stage === 'policy' ? 'Локальное предложение по правилам' : action.stage || action.kind)}</strong> · {action.kind === 'policy_proposal' && action.status === 'pending' ? 'Ожидает рассмотрения · не опубликовано' : statusLabels[action.status] ?? action.status}
        <span className="text-muted"> · {action.kind}</span>
        {action.error && <p className="text-error whitespace-pre-wrap">{action.error}</p>}
      </li>)}</ul>
      {active && result && <p role="status" className="text-sm text-muted">Идёт новый запуск. Показан предыдущий сохранённый результат, версия {result.version}; полнота его проверки указана ниже.</p>}
      {!active && failed && result && <p className="text-sm text-muted">Показан последний доступный результат, версия {result.version}, а не результат неудачного запуска.</p>}
      {workspace && !workspace.result && result && <p className="text-sm text-muted">Текущий ответ не содержит результата. Ниже сохранена последняя загруженная версия {result.version}.</p>}
      {!workspace && !error && !loadError && <p role="status">Загружаем серверное рабочее пространство…</p>}
      {workspace && !result && <p role="status">Сохранённого результата пока нет. {active ? 'После завершения обработки он появится автоматически.' : failed ? 'Неудачный запуск не создал результата; аудио остаётся доступным.' : 'Ожидаем серверную задачу и публикацию результата; готовность анализа пока не подтверждена.'}</p>}
    </Card>
    {result && <ResultChecks result={result} />}
      <Card className="call-section">
        <div className="section-title"><h2>1. Краткий пересказ</h2>{result && <Badge>Версия результата {result.version} · Б6</Badge>}</div>
        <p className="text-sm whitespace-pre-wrap">{result?.summary || 'Сервер пока не передал краткий пересказ.'}</p>
      </Card>
      <Card className="call-section">
        <div className="section-title"><h2>2. Все ошибки по категориям</h2>{result && <Badge>Всего замечаний: {result.findings.length}</Badge>}</div>
        <p className="text-sm text-muted">Все замечания анализа, включая отклонённые и нерассмотренные. Рекомендации показаны отдельно от описания ошибки; окончательное решение принимает руководитель.</p>
        {(Object.keys(categoryLabels) as FindingCategory[]).map(category => {
          const findings = result?.findings.filter(finding => findingCategory(finding) === category) ?? []
          return <section className="grid gap-3" key={category} aria-labelledby={`category-${category}`}>
            <h3 id={`category-${category}`} className="font-semibold">{categoryLabels[category]} · {findings.length}</h3>
            {result && findings.length > 0 ? <ul className="grid gap-3">{findings.map(finding => <FindingCard key={`${result.version}:${finding.id}`} finding={finding} result={result}
              decision={workspace?.decisions.filter(item => item.resultVersion === result.version && item.findingId === finding.id).at(-1)}
              disabled={decisionsDisabled} onEvidence={evidence} onDecide={(decision, editedText) => decide(finding.id, decision, editedText)} />)}</ul>
              : <p className="text-sm text-muted">{result ? 'В доступном результате замечания этой категории не перечислены.' : 'Результат анализа пока не получен.'}</p>}
          </section>
        })}
        <p className="text-sm text-muted">Пустая категория не подтверждает отсутствие ошибок или завершение проверки: учитывайте полноту этапов и ограничения выше. Неизвестная или отсутствующая категория показана в прочих замечаниях, без потери пунктов.</p>
      </Card>
    <WorkspaceTranscript result={result} decisions={workspace?.decisions ?? []} focused={focused} onJump={onJump} />
    <OperatorDraft key={`${result?.version}:${result?.operatorDraft ?? ''}`} result={result} />
    {result && <FeedbackDrawer open={feedbackOpen} result={result} decisions={workspace?.decisions ?? []} disabled={decisionsDisabled}
      notice={<>{errorBox}{retryBox}</>} onClose={() => setFeedbackOpen(false)} onJump={onJump} onDecide={decide} />}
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
          {active && <p className="text-sm text-muted" role="status">Обработка уже идёт. Текст можно подготовить; отправка доступна после завершения.</p>}
          <div className="flex flex-wrap gap-2"><Button type="submit" loading={busy} disabled={disabled || active || !text.trim()}>Отправить в рабочее пространство</Button>
            <Button variant="outline" disabled={disabled || active} onClick={() => send('feedback')}>Сформировать обратную связь по решениям</Button></div>
        </form>
      </div>
    </Drawer>
  </>
}
