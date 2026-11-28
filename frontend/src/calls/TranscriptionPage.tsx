import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { AudioLines, LoaderCircle } from 'lucide-react'
import { Button, FileDropzone } from '../components/ui'
import { RouteLink } from '../routes'

type Segment = { id: string; start_ms: number; end_ms: number; speaker: string; text: string }
type TranscriptionCall = {
  id: string
  source_file?: string | null
  processing_status: string
  processing_stage?: string | null
  processing_error?: string | null
  block1_status?: string | null
  segments?: Segment[]
}

const API = '/api/workspace'
const MAX_BYTES = 100 * 1024 ** 2
const terminalStatuses = new Set(['analysis_ready', 'needs_transcription', 'failed'])

function seconds(ms: number) {
  const total = Math.floor(ms / 1000)
  return `${String(Math.floor(total / 60)).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}

function statusLabel(call: TranscriptionCall) {
  if (call.processing_status === 'queued') return 'Запись ожидает обработки'
  if (call.processing_status === 'processing') return 'Идёт транскрибация'
  if (call.processing_status === 'analysis_ready') return call.block1_status === 'ready' ? 'Транскрибация завершена' : 'Текст сохранён'
  if (call.processing_status === 'needs_transcription') return 'Нужна настройка ASR'
  if (call.processing_status === 'failed') return 'Не удалось обработать запись'
  return 'Запись сохранена'
}

export function TranscriptionPage() {
  const [files, setFiles] = useState<File[]>([])
  const [call, setCall] = useState<TranscriptionCall | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!call?.id || terminalStatuses.has(call.processing_status)) return
    let cancelled = false
    let timer = 0
    const poll = async () => {
      try {
        const response = await fetch(`${API}/calls/${encodeURIComponent(call.id)}`)
        const body = await response.json().catch(() => null)
        if (!response.ok) throw new Error(body?.detail || 'Не удалось получить состояние транскрибации.')
        if (cancelled) return
        setCall(body as TranscriptionCall)
        if (!terminalStatuses.has(String(body.processing_status))) timer = window.setTimeout(poll, 2000)
      } catch (problem) {
        if (!cancelled) setError(problem instanceof Error ? problem.message : 'Не удалось получить состояние транскрибации.')
      }
    }
    timer = window.setTimeout(poll, 1200)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [call?.id, call?.processing_status])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const file = files[0]
    if (!file || busy) return
    setBusy(true)
    setError('')
    setCall(null)
    const form = new FormData()
    form.append('file', file)
    form.append('agent_name', 'Не указан')
    form.append('transcript_mode', 'mixed')
    try {
      const response = await fetch(`${API}/calls`, { method: 'POST', body: form })
      const body = await response.json().catch(() => null)
      if (!response.ok) throw new Error(body?.detail || 'Не удалось отправить запись на обработку.')
      setCall(body as TranscriptionCall)
      setFiles([])
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : 'Не удалось отправить запись на обработку.')
    } finally {
      setBusy(false)
    }
  }

  const pending = Boolean(call && !terminalStatuses.has(call.processing_status))
  return (
    <section className="mx-auto w-full max-w-4xl space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="mb-2 flex items-center gap-2 text-sm font-bold text-brand"><AudioLines className="size-4" aria-hidden="true" /> Блок 1</p>
          <h1 className="font-display text-3xl font-extrabold tracking-tight">Транскрибация звонка</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-muted">Загрузите аудио, чтобы передать его серверному worker. Состояние и текст обновятся автоматически.</p>
        </div>
        <RouteLink href="/calls" className="call-breadcrumb">Вернуться в журнал</RouteLink>
      </div>

      <form className="space-y-4 rounded-2xl border border-line bg-white p-5 shadow-sm" onSubmit={submit}>
        <FileDropzone files={files} onFilesChange={setFiles} accept=".mp3,.wav,.m4a,.ogg,.webm" maxBytes={MAX_BYTES}
          hint="MP3, WAV, M4A, OGG или WebM · до 100 МБ" disabled={busy} label="Выберите аудиозапись" />
        {error && <p className="text-sm text-error" role="alert">{error}</p>}
        <Button type="submit" loading={busy} disabled={!files.length || busy}>{busy ? 'Отправляем запись…' : 'Запустить транскрибацию'}</Button>
      </form>

      {call && <section className="space-y-4 rounded-2xl border border-line bg-white p-5 shadow-sm" aria-live="polite">
        <div className="flex items-center gap-3">
          {pending && <LoaderCircle className="size-5 animate-spin text-brand" aria-hidden="true" />}
          <div>
            <h2 className="font-bold">{statusLabel(call)}</h2>
            <p className="text-sm text-muted">{call.source_file || 'Аудиозапись'} · {call.processing_stage || call.block1_status || call.processing_status}</p>
          </div>
        </div>
        {call.processing_error && <p className="rounded-lg bg-inset p-3 text-sm text-muted">{call.processing_error}</p>}
        {call.segments?.length ? <ol className="divide-y divide-line">
          {call.segments.map(segment => <li key={segment.id} className="grid gap-1 py-3 sm:grid-cols-[4rem_7rem_1fr] sm:gap-3">
            <span className="font-mono text-sm text-muted">{seconds(segment.start_ms)}</span>
            <span className="text-sm font-semibold">{segment.speaker}</span>
            <span className="text-sm leading-relaxed">{segment.text}</span>
          </li>)}
        </ol> : call.processing_status === 'analysis_ready' ? <p className="text-sm text-muted">Сегменты не получены.</p> : null}
      </section>}
    </section>
  )
}
