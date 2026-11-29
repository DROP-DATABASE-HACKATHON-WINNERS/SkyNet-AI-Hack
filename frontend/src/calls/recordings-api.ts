import type { CallRecord } from './call-data'
import { callsRequest as request } from './workspace-api'

export type RecordingsAccess = { configured: boolean; unlocked: boolean; publicAvailable: boolean }
export type RecordingsPage = { records: CallRecord[]; cursor: string | null }
export type OperatorIdentity = { id: string; name: string }
export function validOperator(operator: OperatorIdentity) {
  const nameLength = Array.from(operator.name.trim()).length
  return /^[A-Za-z0-9_-]{1,64}$/.test(operator.id) && nameLength >= 1 && nameLength <= 120
}
export const openRecordingsWorkspace = () => request<RecordingsAccess>('/access')
export const unlockRecordings = (code: string) => request<RecordingsAccess>('/session', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }),
})
export const listRecordings = (cursor?: string) => request<RecordingsPage>(cursor ? `?cursor=${encodeURIComponent(cursor)}` : '')
export const getRecording = (id: string, signal: AbortSignal) => request<CallRecord>(`/${encodeURIComponent(id)}`, { signal })
export function storeRecording({ blob, fileName, duration, converted }: { blob: Blob; fileName: string; duration: number; converted: boolean }, operator: OperatorIdentity) {
  if (!validOperator(operator)) throw new Error('Укажите стабильный ID оператора (1–64: A–Z, a–z, 0–9, _ или -) и имя от 1 до 120 символов после удаления крайних пробелов.')
  return request<CallRecord>('', {
    method: 'POST', body: blob,
    headers: {
      'Content-Type': 'audio/mpeg', 'X-Recording-Name': encodeURIComponent(fileName),
      'X-Recording-Duration': String(duration), 'X-Recording-Converted': String(converted),
      'X-Operator-Id': operator.id, 'X-Operator-Name': encodeURIComponent(operator.name.trim()),
    },
  })
}
