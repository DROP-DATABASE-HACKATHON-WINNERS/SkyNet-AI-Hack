// HTTP is separate from UI and the synthetic demo. Authentication uses the
// baseline same-origin HttpOnly session; no tokens are stored by the UI.
export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message) }
}
export async function callsRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const controller = new AbortController()
  const cancel = () => controller.abort(options.signal?.reason)
  if (options.signal?.aborted) cancel()
  else options.signal?.addEventListener('abort', cancel, { once: true })
  // Uploads can be large; a timed-out mutation still needs its exact idempotent retry.
  const timer = setTimeout(() => controller.abort(), options.method === 'POST' && options.body instanceof Blob ? 120000 : 30000)
  try {
    const response = await fetch(`/api/calls${path}`, { ...options, signal: controller.signal, credentials: 'same-origin', cache: 'no-store' })
    const data = await response.json().catch(() => null)
    if (!response.ok) throw new ApiError(response.status,
      typeof data?.detail === 'string' ? data.detail : `Сервис недоступен (HTTP ${response.status}).`)
    if (!data) throw new ApiError(502, 'Сервис вернул пустой ответ.')
    return data as T
  } finally {
    clearTimeout(timer)
    options.signal?.removeEventListener('abort', cancel)
  }
}
export type Stage = 'asr' | 'emotions' | 'analysis' | 'summary' | 'feedback'
export const stageLabels: Record<Stage, string> = {
  asr: 'Б1 · Транскрипция', emotions: 'Б2 · Эмоции', analysis: 'Б3 · Анализ',
  summary: 'Б6 · Конспект', feedback: 'Обратная связь по решениям',
}
export type ResultNotice = string | number | boolean | null | ResultNotice[] | { [key: string]: ResultNotice }
export type FindingCategory = 'factual' | 'logical' | 'empathy' | 'other'
export const categoryLabels: Record<FindingCategory, string> = {
  factual: 'Фактические ошибки', logical: 'Логические ошибки',
  empathy: 'Эмпатия и общение', other: 'Прочие замечания',
}
export type WorkspaceSegment = {
  id: string; speaker: string; text: string; startMs: number | null; endMs?: number | null
  findingIds?: string[]
  emotion?: number | null; emotionScore?: number | null; emotionReason?: string | null
  words?: { text: string; char_start?: number; char_end?: number; startMs?: number | null; endMs?: number | null }[]
}
export type WorkspaceFinding = {
  id: string; text: string; recommendation: string; segmentIds: string[]
  category?: FindingCategory | (string & {}) | null
  // Inclusive global word IDs from B3, not character offsets or timestamps.
  spans?: [number, number][]
}
export type WorkspaceResult = {
  version: number
  segments: WorkspaceSegment[]
  findings: WorkspaceFinding[]
  summary: string | null; feedback: string | null
  operatorDraft?: string | null
  status?: string | null
  warnings?: ResultNotice; limitations?: ResultNotice
  stageStatus?: Record<string, string | null> | null
  reviewComplete?: boolean | null
  feedbackReadiness?: string | null; feedbackStatus?: string | null
}
export type Workspace = {
  revision: number
  messages: { id: string; role: string; text: string; operatorId: string | null; operatorName: string | null }[]
  actions: { id: string; kind: string; stage: string; status: string; error?: string | null }[]
  result: WorkspaceResult | null
  decisions: { findingId: string; decision: 'accept' | 'edit' | 'reject'; text: string | null; resultVersion: number }[]
}
export const findingCategory = (finding: WorkspaceFinding): FindingCategory =>
  Object.hasOwn(categoryLabels, finding.category ?? '') ? finding.category as FindingCategory : 'other'
// Either side of the server's evidence link is sufficient. Preserve source order.
export const findingSegments = (result: WorkspaceResult, finding: WorkspaceFinding) =>
  result.segments.filter(segment => finding.segmentIds?.includes(segment.id) || segment.findingIds?.includes(finding.id))
export const workspaceProcessing = (workspace: Workspace) =>
  workspace.actions.some(action => action.kind === 'rerun' && ['pending', 'queued', 'running'].includes(action.status))
export type Folder = { operatorId: string | null; operatorName: string | null; count: number }
export type FolderRecord = { id: string; title: string }
export type ChatRequest = { requestId: string; expectedRevision: number; text: string; stage?: Stage }
export type DecisionRequest = { requestId: string; expectedRevision: number; findingId: string; decision: 'accept' | 'edit' | 'reject'; text?: string }
export type WorkspaceCommand = { kind: 'chat'; body: ChatRequest } | { kind: 'decision'; body: DecisionRequest }
const workspacePath = (id: string) => `/${encodeURIComponent(id)}/workspace`
export const getWorkspace = (id: string, signal?: AbortSignal) => callsRequest<Workspace>(workspacePath(id), { signal })
export const listFolders = (signal?: AbortSignal) => callsRequest<{ folders: Folder[] }>('/workspace/folders', { signal })
export const getFolder = (operatorId: string, signal?: AbortSignal) =>
  callsRequest<{ records: FolderRecord[] }>(`/workspace/folders/${encodeURIComponent(operatorId)}`, { signal })
// Retry this exact object, including id and revision. A 409 is not a transport retry.
export const runWorkspaceCommand = (id: string, command: WorkspaceCommand) =>
  callsRequest<Workspace>(`${workspacePath(id)}/${command.kind}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(command.body),
  })
