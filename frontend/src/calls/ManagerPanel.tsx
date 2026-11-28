import { Mail, RefreshCw, Save, Sparkles, Users } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Card, Input, Modal, Textarea } from '../components/ui'
import { timecode } from './call-data'
import { importOperators } from './review-api'
import type { Draft, ReviewWorkspace } from './review-api'

export function OperatorImportDialog({ onClose, onImported }: { onClose: () => void; onImported: () => void }) {
  const [csv, setCsv] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  return <Modal open title="Загрузить операторов" onClose={onClose}>
    <form className="space-y-4" onSubmit={async (event) => {
      event.preventDefault()
      setPending(true)
      setError('')
      try { await importOperators(csv); onImported() }
      catch (problem) { setError((problem as Error).message) }
      finally { setPending(false) }
    }}>
      <p className="text-sm text-muted">Загрузите CSV с колонками «Имя» и «Email». Записи с одинаковой почтой обновляются.</p>
      <label className="grid gap-2 text-sm font-semibold">Файл CSV
        <Input type="file" accept=".csv,text/csv" disabled={pending} onChange={async (event) => {
          const file = event.currentTarget.files?.[0]
          if (!file) return
          if (file.size > 150_000) { setError('Файл должен быть меньше 150 КБ.'); return }
          try { setCsv(await file.text()); setError('') }
          catch { setError('Не удалось прочитать файл.') }
        }} />
      </label>
      <label className="grid gap-2 text-sm font-semibold">Список операторов
        <Textarea value={csv} maxLength={150000} rows={5} placeholder={'Имя;Email\nИван Иванов;ivan@example.com'} disabled={pending} onChange={event => setCsv(event.currentTarget.value)} />
      </label>
      {error && <p role="alert" className="text-sm text-error">{error}</p>}
      <Button type="submit" loading={pending} disabled={!csv.trim()}><Users aria-hidden="true" className="size-4" /> Импортировать</Button>
    </form>
  </Modal>
}

type ManagerPanelProps = {
  workspace: ReviewWorkspace; draft: Draft; hasTranscript: boolean; busy: boolean
  onChange: (draft: Draft) => void; onSave: () => void; onReview: () => void
  onRegenerateSummary: () => void; onWrite: () => void; onJump?: (at: number) => void
}

export function ManagerPanel({ workspace, draft, hasTranscript, busy, onChange, onSave, onReview, onRegenerateSummary, onWrite, onJump }: ManagerPanelProps) {
  const { review } = workspace
  return <Card className="call-section" aria-labelledby="manager-panel-title">
    <div className="section-title"><span className="section-icon"><Mail className="size-5" aria-hidden="true" /></span><h2 id="manager-panel-title">Разбор и обратная связь</h2>
      {review.priorityScore != null && <Badge variant="warning">Критичность {review.priorityScore} из 100</Badge>}
    </div>
    <div className="flex flex-wrap gap-2">
      <Button aria-haspopup="dialog" onClick={onWrite}><Mail className="size-4" aria-hidden="true" /> Написать письмо</Button>
      <Button variant="outline" disabled={busy || !workspace.aiConfigured || !hasTranscript} onClick={onReview}>
        <Sparkles className="size-4" aria-hidden="true" /> Найти ошибки и упущенные возможности
      </Button>
    </div>
    {review.findings.length > 0 && <ul className="findings">{review.findings.map(item => <li className="rounded-xl border border-line p-3" key={item.id}>
      <div className="flex flex-wrap items-center gap-2"><strong>{item.title}</strong><Badge variant={item.kind === 'error' ? 'error' : 'info'}>{item.kind === 'error' ? 'Ошибка' : 'Упущенная возможность'}</Badge>
        <button type="button" className="time-chip" onClick={() => onJump?.(item.at)}>{timecode(item.at)}</button>
      </div>
      <p className="text-sm text-muted">{item.detail}</p><p className="text-sm">{item.improvement}</p>
    </li>)}</ul>}
    <div className="grid gap-2">
      <label htmlFor="review-summary" className="text-sm font-semibold">Резюме для руководителя</label>
      <Textarea id="review-summary" rows={3} maxLength={6000} value={draft.summary} disabled={busy} onChange={event => onChange({ ...draft, summary: event.currentTarget.value })} />
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" disabled={busy || !workspace.aiConfigured || !hasTranscript} onClick={onRegenerateSummary}>
          <RefreshCw className="size-4" aria-hidden="true" /> Перегенерировать резюме
        </Button>
        <Button variant="outline" size="sm" disabled={busy || draft.summary === review.summary} onClick={onSave}>
          <Save className="size-4" aria-hidden="true" /> Сохранить резюме
        </Button>
      </div>
      {!workspace.aiConfigured && <p className="text-sm text-muted">Для генерации подключите LLM в технических настройках.</p>}
    </div>
  </Card>
}
