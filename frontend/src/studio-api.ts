export const TEXT_LIMIT = 4000
export const TEXT_TYPES = '.txt,.md,.csv,.json,.jsonl,.log,text/*'

export type Health = { status: 'ok'; bot_enabled: boolean }
export type Run = {
  id: string
  source: 'single' | 'batch'
  name: string
  duration: number | null
} & (
  | { status: 'success'; result: string }
  | { status: 'error'; message: string }
)

export type SessionStats = { requests: number; successes: number; totalSuccessMs: number }

export function countRun(stats: SessionStats, run: Run): SessionStats {
  if (run.duration === null) return stats
  return {
    requests: stats.requests + 1,
    successes: stats.successes + Number(run.status === 'success'),
    totalSuccessMs: stats.totalSuccessMs + (run.status === 'success' ? run.duration : 0),
  }
}

function validateText(value: string) {
  const text = value.trim()
  if (!text) throw new Error('Введите текст или выберите непустой текстовый файл.')
  if (Array.from(text).length > TEXT_LIMIT) throw new Error(`Допустимо до ${TEXT_LIMIT} символов.`)
  return text
}

export function isTextFile(file: File) {
  return file.type.startsWith('text/') || /\.(txt|md|csv|json|jsonl|log)$/i.test(file.name)
}

export async function readTextFile(file: File) {
  return validateText(await file.text())
}

export async function fetchHealth(): Promise<Health> {
  const response = await fetch('/health', { cache: 'no-store', signal: AbortSignal.timeout(5000) })
  if (!response.ok) throw new Error('API недоступно.')
  const body = await response.json()
  if (body?.status !== 'ok' || typeof body.bot_enabled !== 'boolean') throw new Error('Неизвестный формат статуса.')
  return body
}

export async function predict(name: string, source: Run['source'], input: () => string | Promise<string>): Promise<Run> {
  const run = { id: crypto.randomUUID?.() ?? String(Math.random()).slice(2), source, name }
  let started: number | null = null

  try {
    const text = validateText(await input())
    started = performance.now()
    const response = await fetch('/api/predict', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
      signal: AbortSignal.timeout(15000),
    })
    if (!response.ok) throw new Error(`API вернуло HTTP ${response.status}.`)

    const payload = await response.json()
    if (typeof payload?.result !== 'string') throw new Error('API вернуло ответ в неожиданном формате.')
    return { ...run, status: 'success', result: payload.result, duration: performance.now() - started }
  } catch (error) {
    const message = error instanceof Error && !(error instanceof TypeError)
      ? error.name === 'TimeoutError' ? 'API не успело ответить.' : error.message
      : 'Не удалось выполнить запрос к API.'
    return { ...run, status: 'error', message, duration: started === null ? null : performance.now() - started }
  }
}

export function formatDuration(ms: number | null) {
  return ms === null ? '—' : `${Math.round(ms)} мс`
}
