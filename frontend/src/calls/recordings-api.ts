import type { CallRecord } from './call-data'

export type ServerAI = { state: 'ready' | 'key_missing' | 'workspace_not_linked'; model: string | null }
export type RecordingsAccess = { configured: boolean; unlocked: boolean; publicAvailable: boolean; workspaceId?: string; serverAI?: ServerAI | null }
export type RecordingsPage = { records: CallRecord[]; cursor: string | null }
export type OperatorIdentity = { id: string; name: string }
const base = '/api/calls'

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${base}${path}`, { cache: 'no-store', ...options })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    throw new Error(typeof error?.detail === 'string' ? error.detail : 'Не удалось связаться с хранилищем записей.')
  }
  return response.json()
}

let openingWorkspace: Promise<RecordingsAccess> | undefined

export function openRecordingsWorkspace() {
  if (!openingWorkspace) {
    // Intentionally bodyless, default same-origin fetch. The launcher owns the
    // HttpOnly cookie; an older server may only support an existing session.
    openingWorkspace = request<RecordingsAccess>('/workspace', { method: 'POST' })
      .catch(() => request<RecordingsAccess>('/access'))
      .finally(() => { openingWorkspace = undefined })
  }
  return openingWorkspace
}

export function listRecordings(cursor?: string, signal?: AbortSignal) {
  return request<RecordingsPage>(cursor ? `?cursor=${encodeURIComponent(cursor)}` : '', { signal })
}

export function getRecording(id: string, signal: AbortSignal) {
  return request<CallRecord>(`/${encodeURIComponent(id)}`, { signal })
}

export function storeRecording({ blob, fileName, duration, converted }: { blob: Blob; fileName: string; duration: number; converted: boolean }, operator?: OperatorIdentity) {
  if (operator && (!/^[A-Za-z0-9_-]{1,64}$/.test(operator.id) || !operator.name.trim() || operator.name.trim().length > 120 || /[\u0000-\u001f\u007f]/.test(operator.name))) {
    throw new Error('Проверьте ID и имя оператора.')
  }
  return request<CallRecord>('', {
    method: 'POST', body: blob,
    headers: {
      'Content-Type': 'audio/mpeg', 'X-Recording-Name': encodeURIComponent(fileName),
      'X-Recording-Duration': String(duration), 'X-Recording-Converted': String(converted),
      ...(operator ? { 'X-Operator-Id': operator.id, 'X-Operator-Name': encodeURIComponent(operator.name.trim()) } : {}),
    },
  })
}
