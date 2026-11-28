import type { CallRecord } from './call-data'

export type RecordingsAccess = { configured: boolean; shared?: boolean; unlocked: boolean; publicAvailable: boolean }
export type RecordingsPage = { records: CallRecord[]; cursor: string | null }
const base = '/api/calls'

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`${base}${path}`, options)
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    throw new Error(typeof error?.detail === 'string' ? error.detail : 'Не удалось связаться с хранилищем записей.')
  }
  return response.json()
}

let openingWorkspace: Promise<RecordingsAccess> | undefined

export function openRecordingsWorkspace() {
  if (!openingWorkspace) {
    openingWorkspace = request<RecordingsAccess>('/workspace', { method: 'POST' }).finally(() => { openingWorkspace = undefined })
  }
  return openingWorkspace
}

export function listRecordings(cursor?: string) {
  return request<RecordingsPage>(cursor ? `?cursor=${encodeURIComponent(cursor)}` : '')
}

export function getRecording(id: string, signal: AbortSignal) {
  return request<CallRecord>(`/${encodeURIComponent(id)}`, { signal })
}

export function storeRecording({ blob, fileName, duration, converted }: { blob: Blob; fileName: string; duration: number; converted: boolean }) {
  return request<CallRecord>('', {
    method: 'POST', body: blob,
    headers: {
      'Content-Type': 'audio/mpeg', 'X-Recording-Name': encodeURIComponent(fileName),
      'X-Recording-Duration': String(duration), 'X-Recording-Converted': String(converted),
    },
  })
}

export function commentOnPolicy(id: string, finding_index: number, comment: string) {
  return request('/' + encodeURIComponent(id) + '/policy-feedback', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ finding_index, comment })
  })
}

export function openSharedWorkspace(code: string) {
  return request<RecordingsAccess>('/session', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }),
  })
}
