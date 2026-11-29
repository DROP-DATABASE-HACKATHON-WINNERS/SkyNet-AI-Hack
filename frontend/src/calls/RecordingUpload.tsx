import { useState } from 'react'
import { Button, FileDropzone, Input } from '../components/ui'
import { MAX_AUDIO_BYTES } from './audio'
import type { OperatorIdentity } from './recordings-api'

export function RecordingUpload({ available, onAdd, onClose }: {
  available: boolean; onAdd: (file: File, operator?: OperatorIdentity) => Promise<void>; onClose?: () => void
}) {
  const [files, setFiles] = useState<File[]>([])
  const [id, setId] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const assigned = Boolean(id.trim() || name.trim())
  const validIdentity = !assigned || (/^[A-Za-z0-9_-]{1,64}$/.test(id.trim()) && Boolean(name.trim()))
  return <form className="space-y-4" onSubmit={async event => {
    event.preventDefault()
    if (!available || !files[0] || busy || !validIdentity) return
    setBusy(true); setError('')
    try {
      await onAdd(files[0], assigned ? { id: id.trim(), name: name.trim() } : undefined)
      setFiles([]); onClose?.()
    } catch (problem) { setError(problem instanceof Error ? problem.message : 'Не удалось сохранить запись.') }
    finally { setBusy(false) }
  }}>
    <p className="text-sm leading-relaxed text-muted">MP3 или WAV до 30 МиБ. WAV преобразуется в MP3 в браузере. Запись сохраняется на сервере, а не в памяти вкладки.</p>
    {!available && <p className="text-sm text-muted" role="status">Частная сессия недоступна. Загрузка и запуск обработки отключены; доступное демо можно открыть в журнале.</p>}
    <FileDropzone files={files} onFilesChange={next => { setError(''); setFiles(next) }} accept=".mp3,.wav" maxBytes={MAX_AUDIO_BYTES} hint="Один файл до 30 МиБ" disabled={!available || busy} />
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="grid gap-2 text-sm font-semibold">ID оператора · необязательно
        <Input value={id} maxLength={64} disabled={!available || busy} pattern="[A-Za-z0-9_-]{1,64}" required={assigned} onChange={event => setId(event.currentTarget.value)} />
      </label>
      <label className="grid gap-2 text-sm font-semibold">Имя оператора
        <Input value={name} maxLength={120} disabled={!available || busy} required={assigned} onChange={event => setName(event.currentTarget.value)} />
      </label>
    </div>
    <p className="text-sm text-muted">ID: латиница, цифры, «_», «-». ID и имя передаются только вместе: это подпись загрузки и папка оператора, не вход и не права доступа. Новая запись автоматически ставится на обработку и без назначения оператора; состояние очереди и результат обновляются в карточке. Для выполнения нужен работающий worker.</p>
    <p className="text-sm text-muted">При ошибке загрузки проверьте журнал перед повтором: сервер мог уже сохранить аудио, повтор не идемпотентен.</p>
    {error && <p className="text-sm text-error" role="alert">{error}</p>}
    <div className="flex flex-wrap justify-end gap-2">
      {onClose && <Button variant="outline" disabled={busy} onClick={onClose}>Закрыть</Button>}
      <Button type="submit" loading={busy} disabled={!available || !files.length || !validIdentity}>Сохранить и открыть запись</Button>
    </div>
  </form>
}
