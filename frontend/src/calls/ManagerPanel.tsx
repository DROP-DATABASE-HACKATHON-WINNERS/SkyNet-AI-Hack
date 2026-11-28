import { Mail, RefreshCw, Save, Sparkles, Users } from 'lucide-react'
import { useState } from 'react'
import { Badge, Button, Card, Input, Modal, Select, Textarea } from '../components/ui'
import { timecode } from './call-data'
import { importOperators } from './review-api'
import type { Draft, MailSettings, ReviewWorkspace } from './review-api'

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
  workspace: ReviewWorkspace; draft: Draft; hasTranscript: boolean; busy: boolean; demo?: boolean
  mail: MailSettings; onMailSettings: () => void
  onChange: (draft: Draft) => void; onSave: () => void; onSend: () => void; onReview: () => void
  onRegenerateSummary: () => void; onJump?: (at: number) => void
}

export function ManagerPanel({ workspace, draft, hasTranscript, busy, demo, mail, onMailSettings, onChange, onSave, onSend, onReview, onRegenerateSummary, onJump }: ManagerPanelProps) {
  const [confirm, setConfirm] = useState(false)
  const { review } = workspace
  const operator = workspace.operators.find(item => item.id === draft.operatorId)
  const recipient = demo ? draft.demoRecipient : operator?.email
  const dirty = (['operatorId', 'demoRecipient', 'summary', 'subject', 'body'] as const).some(key => draft[key] !== review[key])
  const hasMail = Boolean(mail.provider && mail.sender.trim() && mail.password)
  const canSend = workspace.mailConfigured && (!workspace.requiresMailProfile || hasMail) && recipient && draft.subject.trim() && draft.body.trim()
    && !dirty && !['sending', 'sent', 'unknown'].includes(review.delivery ?? '')
  return <Card className="call-section" aria-labelledby="manager-panel-title">
    <div className="section-title"><span className="section-icon"><Mail className="size-5" aria-hidden="true" /></span><h2 id="manager-panel-title">Разбор и обратная связь</h2>
      {review.priorityScore != null && <Badge variant="warning">Критичность {review.priorityScore} из 100</Badge>}
    </div>
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" disabled={busy || !workspace.aiConfigured || !hasTranscript} onClick={onReview}>
        <Sparkles className="size-4" aria-hidden="true" /> Найти ошибки и упущенные возможности
      </Button>
    </div>
    {!workspace.aiConfigured && <p className="text-sm text-muted">Для перегенерации подключите AI-провайдер в технических настройках.</p>}
    {review.findings.length > 0 && <ul className="findings">{review.findings.map((item) => <li className="rounded-xl border border-line p-3" key={item.id}>
      <div className="flex flex-wrap items-center gap-2"><strong>{item.title}</strong><Badge variant={item.kind === 'error' ? 'error' : 'info'}>{item.kind === 'error' ? 'Ошибка' : 'Упущенная возможность'}</Badge>
        <button type="button" className="time-chip" onClick={() => onJump?.(item.at)}>{timecode(item.at)}</button>
      </div>
      <p className="text-sm text-muted">{item.detail}</p><p className="text-sm">{item.improvement}</p>
    </li>)}</ul>}
    <div className="grid gap-3">
      {demo ? (
        <label className="grid gap-2 text-sm font-semibold">Email для тестового письма
          <Input type="email" maxLength={254} placeholder="Ваш email" value={draft.demoRecipient ?? ''} disabled={busy}
            onChange={event => onChange({ ...draft, demoRecipient: event.currentTarget.value.trim() || null })} />
        </label>
      ) : (
        <label className="grid gap-2 text-sm font-semibold">Оператор
          <Select value={draft.operatorId ?? ''} disabled={busy} onChange={event => onChange({ ...draft, operatorId: event.currentTarget.value || null })}>
            <option value="">Не назначен</option>{workspace.operators.map(item => <option key={item.id} value={item.id}>{item.name} · {item.email}</option>)}
          </Select>
        </label>
      )}
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor="review-summary" className="text-sm font-semibold">Резюме для руководителя</label>
          <Button variant="outline" size="sm" disabled={busy || !workspace.aiConfigured || !hasTranscript} onClick={onRegenerateSummary}>
            <RefreshCw className="size-4" aria-hidden="true" /> Перегенерировать резюме
          </Button>
        </div>
        <Textarea id="review-summary" rows={3} maxLength={6000} value={draft.summary} disabled={busy} onChange={event => onChange({ ...draft, summary: event.currentTarget.value })} />
      </div>
      <label className="grid gap-2 text-sm font-semibold">Тема письма
        <Input maxLength={180} value={draft.subject} disabled={busy} onChange={event => onChange({ ...draft, subject: event.currentTarget.value })} />
      </label>
      <label className="grid gap-2 text-sm font-semibold">{demo ? 'Тестовое письмо' : 'Письмо оператору'}
        <Textarea rows={8} maxLength={16000} value={draft.body} disabled={busy} onChange={event => onChange({ ...draft, body: event.currentTarget.value })} />
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={onMailSettings}><Mail className="size-4" aria-hidden="true" /> Настройки почты</Button>
        {!workspace.mailConfigured && <p className="text-sm text-muted">Почтовый сервис не подключён к сайту. Черновик можно сохранить.</p>}
        {workspace.mailConfigured && workspace.requiresMailProfile && !hasMail && <p className="text-sm text-muted">Подключите свой ящик для отправки.</p>}
      </div>
      {review.delivery === 'sent' && <p className="text-sm text-success" role="status">Письмо отправлено.</p>}
      {review.delivery === 'unknown' && <p className="text-sm text-error" role="status">Статус доставки неизвестен. Проверьте исходящие письма перед повторной отправкой.</p>}
      {review.delivery === 'failed' && <p className="text-sm text-error" role="status">Почтовый сервис отклонил письмо.</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" disabled={busy || !dirty} onClick={onSave}><Save className="size-4" aria-hidden="true" /> Сохранить</Button>
        <Button disabled={busy || !canSend} onClick={() => setConfirm(true)}><Mail className="size-4" aria-hidden="true" /> {demo ? 'Отправить тестовое письмо' : 'Отправить письмо'}</Button>
      </div>
    </div>
    <Modal open={confirm} onClose={() => setConfirm(false)} title="Отправить обратную связь?">
      <p className="mb-4 break-words text-sm">Получатель {operator ? `${operator.name} (${recipient})` : recipient}.</p>
      {hasMail && <p className="mb-4 break-words text-sm">Отправитель {mail.sender}{mail.signature.trim() && '. Подпись будет добавлена к письму.'}</p>}
      <Button disabled={!canSend} onClick={() => { setConfirm(false); onSend() }}>Подтвердить отправку</Button>
    </Modal>
  </Card>
}
